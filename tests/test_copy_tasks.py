"""The one-time SQLite-to-Postgres copy (SPEC.md 7.1, requirements 13 and 19).

scripts/copy_tasks.py runs as three steps, each as its own login:
    copy SQLITE_FILE      app user
    move-id-counter       migration user
    verify SQLITE_FILE    app user

Runs against its own throwaway Postgres (users created and migrations run the real way), so a
copy step that went wrong can't break other test files. Each step runs as a real subprocess
with only the login it needs in its environment, exactly as the k3s Jobs run it.

SQLite files are built in tmp_path with the exact v1 schema.
"""
import hashlib
import html
import re
import sqlite3
import urllib.parse
import urllib.request
from pathlib import Path

import pytest

from tests.conftest import run_tool, start_postgres, stop_postgres
from tests.startup_helpers import assert_no_password, distinctive_password, running_app

V1_SCHEMA = (
    "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL, "
    "notes TEXT NOT NULL DEFAULT '', done INTEGER NOT NULL DEFAULT 0, position INTEGER NOT NULL DEFAULT 0)"
)
TOOL = "scripts.copy_tasks"

# Every task's text in these tests carries this marker, so "no task text in the output"
# can be checked for every run.
MARK = "Secr3tTaskText"


@pytest.fixture(scope="module")
def server():
    s = start_postgres()
    try:
        yield s
    finally:
        stop_postgres(s.container)


@pytest.fixture(autouse=True)
def clean_tasks(server):
    """Every test starts with no tasks and the ID counter at 1 (done as the table owner)."""
    with server.connect("migration") as conn:
        conn.execute("TRUNCATE tasks RESTART IDENTITY")
    yield


# ---------- helpers ----------

def make_sqlite(path: Path, rows: list[tuple] = (), schema: str = V1_SCHEMA) -> Path:
    """A SQLite file with the v1 tasks table and these (id, text, notes, done, position) rows."""
    conn = sqlite3.connect(path)
    try:
        conn.execute(schema)
        if rows:
            conn.executemany("INSERT INTO tasks (id, text, notes, done, position) VALUES (?, ?, ?, ?, ?)", rows)
        conn.commit()
    finally:
        conn.close()
    return path


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def run(server, *args, env=None):
    """Run one copy step. Default login: the one the step is meant to run as."""
    if env is None:
        env = server.env(migration=True) if args[0] == "move-id-counter" else server.env(app=True)
    result = run_tool([TOOL, *map(str, args)], env, check=False)
    output = result.stdout + result.stderr
    assert_no_password(output, server.app_password, server.migration_password, server.superuser_password)
    assert MARK not in output, "a task's text appears in the output"
    return result


def pg_tasks(server) -> list[tuple]:
    with server.connect("superuser") as conn:
        return conn.execute("SELECT id, text, notes, done, position FROM tasks ORDER BY id").fetchall()


def as_postgres(rows) -> list[tuple]:
    """What the SQLite rows look like in Postgres: done 0/1 becomes false/true."""
    return [(i, t, n, bool(d), p) for i, t, n, d, p in sorted(rows)]


def next_id(server) -> int:
    """The id the next new task would get, without using it up (read as the superuser)."""
    with server.connect("superuser") as conn:
        last, called = conn.execute("SELECT last_value, is_called FROM tasks_id_seq").fetchone()
    return last + 1 if called else last


def full_procedure(server, path: Path) -> None:
    r = run(server, "copy", path)
    assert r.returncode == 0, r.stderr
    r = run(server, "move-id-counter")
    assert r.returncode == 0, r.stderr
    r = run(server, "verify", path)
    assert r.returncode == 0, r.stderr


def assert_bad_input(server, path: Path, *, expect: str = "") -> None:
    """copy (and verify) refuse this file with exit 1, a FAILED message, and nothing saved."""
    before = file_hash(path) if path.is_file() else None
    for step in ("copy", "verify"):
        r = run(server, step, path)
        assert r.returncode == 1, (step, r.stdout, r.stderr)
        assert "FAILED" in r.stderr
        if expect:
            assert expect in r.stderr, r.stderr
        assert pg_tasks(server) == []
    if before is not None:
        assert file_hash(path) == before


# Tasks covering SPEC req 19: quotes, emoji, maximum-length text (200) and notes (2000), done
# tasks, reordered tasks (positions not in id order, gaps in ids, tied positions).
SAMPLE = [
    (1, f"{MARK} plain", "", 0, 3),
    (2, f"{MARK} it's \"quoted\" `back` \\slash\\ ''", "notes with 'single' and \"double\" quotes", 0, 1),
    (4, f"{MARK} emoji \U0001F600\U0001F44D\U0001F3FD éè 中文 مرحبا", "\U0001F680" * 10, 0, 2),
    (7, MARK + "x" * (200 - len(MARK)), "n" * 2000, 0, 5),
    (8, f"{MARK} done task", "finished", 1, 4),
    (9, MARK + "\U0001F600" * (200 - len(MARK)), "\U0001F600" * 2000, 1, 0),
    (15, f"{MARK} '); DROP TABLE tasks; --", "1' OR '1'='1", 0, 0),
    (16, f"{MARK} <script>alert(1)</script>", "<b>bold</b> &amp; <img src=x onerror=alert(1)>", 0, 5),
    (40, f"{MARK}   leading and trailing spaces   ", "line one\nline two\r\n\ttabbed  ", 1, -3),
    (41, f"{MARK} {{{{ 7*7 }}}} {{% raw %}}", "%s %(x)s :id ? $1", 0, 9),
]


def test_sample_is_what_req_19_asks_for():
    texts = [r[1] for r in SAMPLE]
    assert max(len(t) for t in texts) == 200
    assert max(len(r[2]) for r in SAMPLE) == 2000
    assert any(r[3] == 1 for r in SAMPLE)
    ids = [r[0] for r in SAMPLE]
    assert sorted(ids, key=lambda i: next(r[4] for r in SAMPLE if r[0] == i)) != ids  # reordered
    assert ids != list(range(1, len(ids) + 1))  # gaps


# ---------- normal case ----------

def test_full_procedure_copies_every_task_exactly(server, tmp_path):
    path = make_sqlite(tmp_path / "taskforge.db", SAMPLE)
    r = run(server, "copy", path)
    assert r.returncode == 0, r.stderr
    assert f"copied {len(SAMPLE)} task(s)" in r.stdout
    assert pg_tasks(server) == as_postgres(SAMPLE)

    r = run(server, "move-id-counter")
    assert r.returncode == 0, r.stderr
    assert "next new task gets id 42" in r.stdout
    assert next_id(server) == 42

    r = run(server, "verify", path)
    assert r.returncode == 0, r.stderr
    assert f"verified: {len(SAMPLE)} task(s)" in r.stdout
    # verify's test task was taken back.
    assert pg_tasks(server) == as_postgres(SAMPLE)


def test_text_is_stored_byte_for_byte(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    with server.connect("superuser") as conn:
        got = conn.execute(
            "SELECT id, char_length(text), char_length(notes), md5(text), md5(notes) FROM tasks ORDER BY id"
        ).fetchall()
    want = [
        (i, len(t), len(n), hashlib.md5(t.encode()).hexdigest(), hashlib.md5(n.encode()).hexdigest())
        for i, t, n, _, _ in sorted(SAMPLE)
    ]
    assert got == want


def test_injection_text_is_stored_literally_and_tables_untouched(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    with server.connect("superuser") as conn:
        assert conn.execute("SELECT text, notes FROM tasks WHERE id = 15").fetchone() == (SAMPLE[6][1], SAMPLE[6][2])
        assert conn.execute("SELECT text FROM tasks WHERE id = 16").fetchone() == (SAMPLE[7][1],)
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()]
    assert tables == ["alembic_version", "tasks"]


def test_order_is_the_same_as_v1(server, tmp_path):
    """The app lists tasks by (position, id); the copied tasks must come out in the same order
    as v1 listed them from SQLite."""
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    conn = sqlite3.connect(path)
    v1_order = [r[0] for r in conn.execute("SELECT id FROM tasks ORDER BY position, id")]
    conn.close()
    full_procedure(server, path)
    with server.connect("superuser") as pg:
        pg_order = [r[0] for r in pg.execute("SELECT id FROM tasks ORDER BY position, id")]
    assert pg_order == v1_order
    assert v1_order != sorted(v1_order)


def test_large_ids_and_positions(server, tmp_path):
    rows = [(5, f"{MARK} a", "", 0, 2**62), (2**62, f"{MARK} b", "", 1, -(2**62))]
    path = make_sqlite(tmp_path / "t.db", rows)
    full_procedure(server, path)
    assert pg_tasks(server) == as_postgres(rows)
    # move-id-counter set it to 2**62 + 1; verify's test task used that number up.
    assert next_id(server) == 2**62 + 2


def test_many_tasks(server, tmp_path):
    rows = [(i * 3, f"{MARK} {i}", f"n{i}", i % 2, 1000 - i) for i in range(1, 1201)]
    path = make_sqlite(tmp_path / "t.db", rows)
    full_procedure(server, path)
    assert pg_tasks(server) == as_postgres(rows)


def test_rows_deleted_in_v1_leave_gaps_and_autoincrement_is_irrelevant(server, tmp_path):
    """v1 used AUTOINCREMENT; deleted rows leave ids that never come back. Only the ids still
    present are copied, and the counter goes past the highest one that is present."""
    path = make_sqlite(tmp_path / "t.db", [(1, f"{MARK} a", "", 0, 0), (2, f"{MARK} b", "", 0, 1),
                                           (3, f"{MARK} c", "", 0, 2)])
    conn = sqlite3.connect(path)
    conn.execute("DELETE FROM tasks WHERE id IN (1, 3)")
    conn.commit()
    conn.close()
    full_procedure(server, path)
    assert [r[0] for r in pg_tasks(server)] == [2]
    assert next_id(server) == 4  # 3 after move-id-counter; verify used 3 up


# ---------- adding a new task after the copy, through the real app ----------

def test_new_task_through_the_real_app_after_copy(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    highest = max(r[0] for r in SAMPLE)

    with running_app(server.env(app=True)) as url:
        with urllib.request.urlopen(f"{url}/", timeout=10) as r:
            before = r.read().decode()
        open_rows = sorted((r for r in SAMPLE if not r[3]), key=lambda r: (r[4], r[0]))
        done_rows = sorted((r for r in SAMPLE if r[3]), key=lambda r: (r[4], r[0]))
        # Open tasks: in the same order as v1 (data-id on each list item).
        open_ids = [int(i) for i in re.findall(r'data-id="(\d+)"', before)]
        assert open_ids == [r[0] for r in open_rows]
        # Completed tasks (no data-id): their escaped text appears in v1's order.
        spots = [before.index(html.escape(r[1], quote=False)) for r in done_rows]
        assert spots == sorted(spots)
        # HTML in task text is shown as text, never run.
        assert "<script>alert(1)</script>" not in before
        assert "&lt;script&gt;alert(1)&lt;/script&gt;" in before
        assert "<img src=x" not in before
        # Template syntax in task text is shown as typed, not run by Jinja2.
        assert "{{ 7*7 }} {% raw %}" in before

        data = urllib.parse.urlencode({"text": "added after the copy", "notes": "new"}).encode()
        req = urllib.request.Request(f"{url}/tasks", data=data, method="POST")
        with urllib.request.urlopen(req, timeout=10) as r:  # follows the 303 back to /
            assert r.status == 200
            after = r.read().decode()

    with server.connect("superuser") as conn:
        new = conn.execute("SELECT id, notes, done, position FROM tasks WHERE text = 'added after the copy'").fetchall()
    assert len(new) == 1
    new_id, notes, done, position = new[0]
    assert new_id > highest
    assert (notes, done) == ("new", False)
    assert position == max(r[4] for r in SAMPLE) + 1
    # Copied tasks are untouched; the new one is at the bottom of the open list.
    assert [r for r in pg_tasks(server) if r[0] != new_id] == as_postgres(SAMPLE)
    open_ids_after = [int(i) for i in re.findall(r'data-id="(\d+)"', after)]
    assert open_ids_after == [r[0] for r in open_rows] + [new_id]


def test_new_task_after_copy_as_app_user_gets_next_id(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    with server.connect("app") as conn:
        ids = [conn.execute("INSERT INTO tasks (text) VALUES (%s) RETURNING id", (f"n{i}",)).fetchone()[0]
               for i in range(3)]
    # verify used up (and gave back) one number: 42 is skipped, which is harmless.
    assert ids[0] > 41
    assert ids == [ids[0], ids[0] + 1, ids[0] + 2]


# ---------- empty input ----------

def test_empty_sqlite_file_copies_zero_tasks(server, tmp_path):
    path = make_sqlite(tmp_path / "empty.db")
    r = run(server, "copy", path)
    assert r.returncode == 0, r.stderr
    assert "copied 0 task(s)" in r.stdout
    r = run(server, "move-id-counter")
    assert r.returncode == 0, r.stderr
    assert "needs no change" in r.stdout
    r = run(server, "verify", path)
    assert r.returncode == 0, r.stderr
    assert "verified: 0 task(s)" in r.stdout
    assert pg_tasks(server) == []
    with server.connect("app") as conn:
        assert conn.execute("INSERT INTO tasks (text) VALUES ('x') RETURNING id").fetchone()[0] >= 1


def test_move_id_counter_on_empty_table_changes_nothing(server):
    before = next_id(server)
    r = run(server, "move-id-counter")
    assert r.returncode == 0, r.stderr
    assert next_id(server) == before == 1


def test_zero_byte_file_is_refused(server, tmp_path):
    path = tmp_path / "zero.db"
    path.write_bytes(b"")
    assert_bad_input(server, path, expect="Could not read tasks")
    assert path.read_bytes() == b""


# ---------- refusals that protect existing data ----------

def test_copy_refuses_a_non_empty_table_and_changes_nothing(server, tmp_path):
    with server.connect("app") as conn:
        conn.execute("INSERT INTO tasks (text, notes, position) VALUES ('already here', 'keep', 7)")
    before = pg_tasks(server)
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    r = run(server, "copy", path)
    assert r.returncode == 1
    assert "already has 1 task(s)" in r.stderr
    assert pg_tasks(server) == before


def test_copy_twice_is_refused_the_second_time(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    r = run(server, "copy", path)
    assert r.returncode == 1
    assert f"already has {len(SAMPLE)} task(s)" in r.stderr
    assert pg_tasks(server) == as_postgres(SAMPLE)


def test_verify_fails_before_move_id_counter_and_passes_after(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)  # includes id 1
    assert run(server, "copy", path).returncode == 0
    r = run(server, "verify", path)
    assert r.returncode == 1
    assert "FAILED" in r.stderr
    assert pg_tasks(server) == as_postgres(SAMPLE)
    assert run(server, "move-id-counter").returncode == 0
    r = run(server, "verify", path)
    assert r.returncode == 0, r.stderr
    assert pg_tasks(server) == as_postgres(SAMPLE)


def test_verify_fails_before_move_id_counter_when_id_1_is_free(server, tmp_path):
    """No id clash for the test task, but its id is still behind the copied ids."""
    rows = [(5, f"{MARK} a", "", 0, 0), (9, f"{MARK} b", "", 0, 1)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert run(server, "copy", path).returncode == 0
    r = run(server, "verify", path)
    assert r.returncode == 1
    assert "ID counter is behind" in r.stderr
    assert pg_tasks(server) == as_postgres(rows)  # the test task was taken back
    assert run(server, "move-id-counter").returncode == 0
    assert run(server, "verify", path).returncode == 0


def test_move_id_counter_twice_is_safe(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    assert run(server, "copy", path).returncode == 0
    for _ in range(2):
        r = run(server, "move-id-counter")
        assert r.returncode == 0, r.stderr
        assert next_id(server) == 42
    assert pg_tasks(server) == as_postgres(SAMPLE)
    assert run(server, "verify", path).returncode == 0


def test_verify_twice_is_safe(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    r = run(server, "verify", path)
    assert r.returncode == 0, r.stderr
    assert pg_tasks(server) == as_postgres(SAMPLE)


def test_verify_detects_a_changed_task_and_names_only_its_id(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    with server.connect("app") as conn:
        conn.execute("UPDATE tasks SET text = text || ' changed' WHERE id = 8")
    r = run(server, "verify", path)
    assert r.returncode == 1
    assert "ids: 8" in r.stderr


@pytest.mark.parametrize("change", [
    "UPDATE tasks SET done = NOT done WHERE id = 1",
    "UPDATE tasks SET position = position + 1 WHERE id = 2",
    "UPDATE tasks SET notes = notes || ' ' WHERE id = 4",
    "DELETE FROM tasks WHERE id = 41",
    "INSERT INTO tasks (id, text) VALUES (100, 'extra')",
])
def test_verify_detects_every_kind_of_difference(server, tmp_path, change):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    with server.connect("migration") as conn:
        conn.execute(change)
    r = run(server, "verify", path)
    assert r.returncode == 1
    assert "FAILED" in r.stderr


def test_verify_against_a_different_sqlite_file_fails(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    full_procedure(server, path)
    other = make_sqlite(tmp_path / "other.db", SAMPLE[:-1])
    r = run(server, "verify", other)
    assert r.returncode == 1
    assert "Task counts differ" in r.stderr


def test_id_at_the_bigint_limit_fails_verify_clearly(server, tmp_path):
    """A copied id at Postgres's largest BIGINT leaves no room for new tasks; verify must say
    adding a task fails rather than pass."""
    rows = [(2**63 - 1, f"{MARK} last", "", 0, 0)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert run(server, "copy", path).returncode == 0
    assert run(server, "move-id-counter").returncode == 0
    r = run(server, "verify", path)
    assert r.returncode == 1
    assert "Adding a test task failed" in r.stderr
    assert pg_tasks(server) == as_postgres(rows)


# ---------- the SQLite file is never changed ----------

def test_sqlite_file_is_unchanged_by_copy_and_verify(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    before = file_hash(path)
    files_before = sorted(p.name for p in tmp_path.iterdir())
    mtime = path.stat().st_mtime_ns
    full_procedure(server, path)
    run(server, "verify", path)
    assert file_hash(path) == before
    assert path.stat().st_mtime_ns == mtime
    assert sorted(p.name for p in tmp_path.iterdir()) == files_before  # no -journal/-wal left


def test_path_with_uri_characters_is_opened_as_a_plain_file(server, tmp_path):
    """? and # in the path must not be read as URI options (e.g. ?mode=rwc)."""
    folder = tmp_path / "we#ird ?mode=rwc&x=%20"
    try:
        folder.mkdir()
    except OSError:
        folder = tmp_path / "we#ird %20 dir"
        folder.mkdir()
    path = make_sqlite(folder / "t#1.db", SAMPLE[:2])
    before = file_hash(path)
    full_procedure(server, path)
    assert pg_tasks(server) == as_postgres(SAMPLE[:2])
    assert file_hash(path) == before


# ---------- bad input: nothing is saved ----------

def test_missing_file(server, tmp_path):
    path = tmp_path / "does-not-exist.db"
    assert_bad_input(server, path, expect="not found")
    assert not path.exists()  # not created by opening it


def test_directory_instead_of_file(server, tmp_path):
    assert_bad_input(server, tmp_path, expect="not found")


def test_file_without_tasks_table(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", schema="CREATE TABLE other (id INTEGER PRIMARY KEY)")
    assert_bad_input(server, path, expect="Could not read tasks")


def test_not_a_sqlite_file(server, tmp_path):
    path = tmp_path / "t.db"
    path.write_text("this is not a database, just some text\n" * 200)
    assert_bad_input(server, path)


def test_tasks_table_missing_a_column(server, tmp_path):
    path = tmp_path / "t.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE tasks (id INTEGER PRIMARY KEY, text TEXT NOT NULL, done INTEGER, position INTEGER)")
    conn.execute("INSERT INTO tasks VALUES (1, 'x', 0, 0)")
    conn.commit()
    conn.close()
    assert_bad_input(server, path, expect="Could not read tasks")


LOOSE_SCHEMA = "CREATE TABLE tasks (id INTEGER PRIMARY KEY, text, notes, done, position)"


def loose_file(tmp_path, bad_row) -> Path:
    """A file whose tasks table has no type rules, holding one good row and one bad one."""
    return make_sqlite(tmp_path / "t.db", [(1, f"{MARK} good", "", 0, 0), bad_row], schema=LOOSE_SCHEMA)


@pytest.mark.parametrize("bad_row, expect", [
    ((2, f"{MARK} d", "", 2, 0), "done is not 0 or 1"),
    ((2, f"{MARK} d", "", -1, 0), "done is not 0 or 1"),
    ((2, f"{MARK} d", "", 1.0, 0), "done is not 0 or 1"),
    ((2, f"{MARK} d", "", "1", 0), "done is not 0 or 1"),
    ((2, f"{MARK} d", "", None, 0), "done is not 0 or 1"),
    ((2, None, "", 0, 0), "text or notes is not text"),
    ((2, f"{MARK} d", None, 0, 0), "text or notes is not text"),
    ((2, 12345, "", 0, 0), "text or notes is not text"),
    ((2, 1.5, "", 0, 0), "text or notes is not text"),
    ((2, b"bytes", "", 0, 0), "text or notes is not text"),
    ((2, f"{MARK} d", b"\x00\x01", 0, 0), "text or notes is not text"),
    ((2, f"{MARK} d", "", 0, "3"), "position is not a whole number"),
    ((2, f"{MARK} d", "", 0, 2.5), "position is not a whole number"),
    ((2, f"{MARK} d", "", 0, None), "position is not a whole number"),
    ((2, f"{MARK} a\x00b", "", 0, 0), "NUL character"),
    ((2, f"{MARK} d", "notes\x00", 0, 0), "NUL character"),
], ids=[
    "done=2", "done=-1", "done=float", "done=text", "done=NULL",
    "text=NULL", "notes=NULL", "text=int", "text=float", "text=blob", "notes=blob",
    "position=text", "position=float", "position=NULL",
    "NUL in text", "NUL in notes",
])
def test_bad_values_are_refused(server, tmp_path, bad_row, expect):
    path = loose_file(tmp_path, bad_row)
    assert_bad_input(server, path, expect=expect)


@pytest.mark.parametrize("bad_id", [0, -1, -(2**63)])
def test_ids_that_are_not_positive_are_refused(server, tmp_path, bad_id):
    path = make_sqlite(tmp_path / "t.db", [(1, f"{MARK} good", "", 0, 0), (bad_id, f"{MARK} bad", "", 0, 1)])
    assert_bad_input(server, path, expect="not a positive whole number")


def test_text_id_is_refused(server, tmp_path):
    """A table whose id column isn't INTEGER PRIMARY KEY can hold text ids."""
    path = make_sqlite(
        tmp_path / "t.db",
        [(1, f"{MARK} good", "", 0, 0), ("abc", f"{MARK} bad", "", 0, 1)],
        schema="CREATE TABLE tasks (id, text, notes, done, position)",
    )
    assert_bad_input(server, path, expect="not a positive whole number")


def test_invalid_utf8_text_is_refused(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", [(1, f"{MARK} good", "", 0, 0)])
    conn = sqlite3.connect(path)
    conn.execute("INSERT INTO tasks (id, text, notes, done, position) VALUES (2, CAST(X'FFFE41' AS TEXT), '', 0, 0)")
    conn.commit()
    conn.close()
    assert_bad_input(server, path)


def test_bad_row_last_saves_nothing_even_though_earlier_rows_are_fine(server, tmp_path):
    rows = [(i, f"{MARK} {i}", "", 0, i) for i in range(1, 50)] + [(50, f"{MARK} 50", "", 7, 50)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert_bad_input(server, path, expect="Task 50")


@pytest.mark.parametrize("args", [
    [],
    ["copy"],
    ["verify"],
    ["unknown-step"],
    ["move-id-counter", "extra-arg"],
], ids=["no step", "copy without file", "verify without file", "unknown step", "extra argument"])
def test_bad_command_line_is_refused(server, args):
    r = run_tool([TOOL, *args], server.env(app=True, migration=True), check=False)
    assert r.returncode == 2  # argparse's "wrong usage" code
    assert "usage" in r.stderr
    assert pg_tasks(server) == []


# ---------- the app's limits: text 1-200 characters, notes up to 2000 ----------
# Zeke's decision: a task outside these limits stops the copy. Nothing is saved, the task is
# never cut short, and the message names the task id, which limit and the length, never the text.

EMOJI = "\U0001F600"  # 1 character, 4 bytes in UTF-8


def text_message(task_id: int, length: int) -> str:
    return f"Task {task_id}: text is {length} characters; the limit is 1 to 200."


def notes_message(task_id: int, length: int) -> str:
    return f"Task {task_id}: notes are {length} characters; the limit is up to 2000."


def assert_refused_for_limit(server, path: Path, message: str, *hidden: str) -> None:
    """copy and verify each print exactly one FAILED line holding this message and nothing
    else (so no task text, which run() also checks via MARK); exit 1; nothing saved; the
    SQLite file unchanged. `hidden` are task texts/notes that must not appear in the output."""
    before = file_hash(path)
    for step in ("copy", "verify"):
        r = run(server, step, path)
        assert r.returncode == 1, (step, r.stdout, r.stderr)
        assert r.stdout == ""
        assert r.stderr.strip() == f"copy_tasks {step}: FAILED: {message}", r.stderr
        for value in hidden:
            if value.strip():
                assert value not in r.stdout + r.stderr
        assert pg_tasks(server) == []
    assert file_hash(path) == before


def test_limits_match_the_app():
    from app.main import NOTES_MAX, TEXT_MAX
    assert (TEXT_MAX, NOTES_MAX) == (200, 2000)


# --- boundaries that are accepted ---

@pytest.mark.parametrize("text_, notes", [
    ("a", ""),                               # text exactly 1, notes empty
    ("é", "n"),                              # 1 character, 2 bytes
    (EMOJI, ""),                             # 1 character, 4 bytes
    (MARK + "t" * (200 - len(MARK)), ""),    # text exactly 200
    (MARK + " t", "n" * 2000),               # notes exactly 2000
    (MARK + "t" * (200 - len(MARK)), "n" * 2000),
    (EMOJI * 200, EMOJI * 2000),             # 800 / 8000 bytes, but 200 / 2000 characters
    (MARK + EMOJI * (200 - len(MARK)), "中" * 2000),
], ids=["text=1", "text=1 two-byte", "text=1 emoji", "text=200", "notes=2000", "both at max",
        "200 and 2000 emoji", "mixed at max"])
def test_text_and_notes_at_the_limits_are_copied_exactly(server, tmp_path, text_, notes):
    rows = [(1, f"{MARK} other", "", 0, 0), (2, text_, notes, 1, 1)]
    path = make_sqlite(tmp_path / "t.db", rows)
    full_procedure(server, path)
    assert pg_tasks(server) == as_postgres(rows)


@pytest.mark.parametrize("text_", [" ", "\t", "\n", " " * 200, " \t\r\n" * 50, " 　"],
                         ids=["one space", "tab", "newline", "200 spaces", "mixed 200", "unicode spaces"])
def test_whitespace_only_text_is_copied_as_is(server, tmp_path, text_):
    """Current behaviour: the copy counts characters and does not trim, so whitespace-only text
    of length 1-200 is copied exactly as v1 stored it."""
    assert 1 <= len(text_) <= 200
    rows = [(1, text_, "  ", 0, 0)]
    path = make_sqlite(tmp_path / "t.db", rows)
    full_procedure(server, path)
    assert pg_tasks(server) == as_postgres(rows)


# --- over the limits: refused, nothing saved ---

@pytest.mark.parametrize("text_, length", [
    ("", 0),
    (MARK + "x" * (201 - len(MARK)), 201),
    (MARK + EMOJI * (201 - len(MARK)), 201),
    (EMOJI * 201, 201),
    (" " * 201, 201),
    (MARK + "y" * 300, 300 + len(MARK)),
    (MARK + "z" * 100_000, 100_000 + len(MARK)),
], ids=["empty", "201", "201 with emoji", "201 emoji", "201 spaces", "300+", "100k"])
def test_text_outside_1_to_200_is_refused(server, tmp_path, text_, length):
    rows = [(1, f"{MARK} good", "", 0, 0), (2, text_, "", 0, 1)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert_refused_for_limit(server, path, text_message(2, length), text_)


@pytest.mark.parametrize("notes, length", [
    (MARK + "n" * (2001 - len(MARK)), 2001),
    (EMOJI * 2001, 2001),
    (MARK + "z" * 5000, 5000 + len(MARK)),
], ids=["2001", "2001 emoji", "5000+"])
def test_notes_over_2000_are_refused(server, tmp_path, notes, length):
    rows = [(1, f"{MARK} good", "", 0, 0), (2, f"{MARK} fine text", notes, 0, 1)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert_refused_for_limit(server, path, notes_message(2, length), notes, f"{MARK} fine text")


def test_text_checked_before_notes_in_the_same_task(server, tmp_path):
    rows = [(3, MARK + "x" * 300, MARK + "n" * 3000, 0, 0)]
    path = make_sqlite(tmp_path / "t.db", rows)
    assert_refused_for_limit(server, path, text_message(3, 300 + len(MARK)), rows[0][1], rows[0][2])


@pytest.mark.parametrize("text_, notes", [
    (f"{MARK} <script>alert(1)</script>" + "x" * 200, ""),
    (f"{MARK} '); DROP TABLE tasks; --" + "x" * 200, ""),
    (f"{MARK} ok", "<img src=x onerror=alert(1)>" + "1' OR '1'='1" * 200),
], ids=["html text", "sql text", "html+sql notes"])
def test_over_long_injection_text_is_refused_and_not_echoed(server, tmp_path, text_, notes):
    rows = [(1, text_, notes, 0, 0)]
    path = make_sqlite(tmp_path / "t.db", rows)
    message = text_message(1, len(text_)) if len(text_) > 200 else notes_message(1, len(notes))
    assert_refused_for_limit(server, path, message, text_, notes)
    for piece in ("<script>", "<img", "DROP TABLE", "OR '1'='1"):
        assert piece not in message
    with server.connect("superuser") as conn:
        tables = [r[0] for r in conn.execute(
            "SELECT tablename FROM pg_tables WHERE schemaname = 'public' ORDER BY 1"
        ).fetchall()]
    assert tables == ["alembic_version", "tasks"]


GOOD = [(i, f"{MARK} {i}", f"notes {i}", i % 2, 100 - i) for i in range(1, 31)]


@pytest.mark.parametrize("where", ["first", "middle", "last"])
@pytest.mark.parametrize("field", ["text", "notes", "empty text"])
def test_one_bad_row_anywhere_saves_nothing(server, tmp_path, where, field):
    bad_id = {"first": 1, "middle": 15, "last": 30}[where]
    rows = []
    for row in GOOD:
        if row[0] == bad_id:
            i, t, n, d, p = row
            if field == "text":
                row, message = (i, MARK + "x" * 201, n, d, p), text_message(i, 201 + len(MARK))
            elif field == "notes":
                row, message = (i, t, MARK + "n" * 2001, d, p), notes_message(i, 2001 + len(MARK))
            else:
                row, message = (i, "", n, d, p), text_message(i, 0)
        rows.append(row)
    path = make_sqlite(tmp_path / "t.db", rows)
    assert_refused_for_limit(server, path, message)


def test_over_limit_task_with_lowest_id_is_reported(server, tmp_path):
    """Rows are read ORDER BY id. Stored out of id order (no INTEGER PRIMARY KEY, so the
    file's physical order is insertion order), the lowest bad id must still be the one named."""
    rows = [
        (50, MARK + "a" * 300, "", 0, 0),          # bad text, inserted first
        (9, f"{MARK} b", MARK + "n" * 2500, 0, 1),  # bad notes, lowest bad id
        (2, f"{MARK} c", "", 0, 2),                 # good, lowest id overall
        (20, "", "", 0, 3),                         # empty text
    ]
    path = make_sqlite(tmp_path / "t.db", rows,
                       schema="CREATE TABLE tasks (id INTEGER, text TEXT, notes TEXT, done INTEGER, position INTEGER)")
    conn = sqlite3.connect(path)
    assert [r[0] for r in conn.execute("SELECT id FROM tasks")] == [50, 9, 2, 20]  # physical order
    conn.close()
    assert_refused_for_limit(server, path, notes_message(9, 2500 + len(MARK)))


def test_over_limit_refusal_leaves_a_non_empty_table_alone(server, tmp_path):
    """The limit check runs before Postgres is touched, so existing tasks are unchanged and
    the message is about the limit, not the non-empty table."""
    with server.connect("app") as conn:
        conn.execute("INSERT INTO tasks (text, notes, position) VALUES ('already here', 'keep', 7)")
    before = pg_tasks(server)
    path = make_sqlite(tmp_path / "t.db", [(1, MARK + "x" * 250, "", 0, 0)])
    r = run(server, "copy", path)
    assert r.returncode == 1
    assert r.stderr.strip() == f"copy_tasks copy: FAILED: {text_message(1, 250 + len(MARK))}"
    assert pg_tasks(server) == before


def test_over_limit_check_happens_before_connecting(server, tmp_path):
    """With no database settings at all, an over-limit file is still refused for the limit:
    the rows are checked before Postgres is touched."""
    path = make_sqlite(tmp_path / "t.db", [(4, "", "", 0, 0)])
    env = {k: v for k, v in server.env(app=True).items() if not k.startswith("DB_")}
    for step in ("copy", "verify"):
        r = run(server, step, path, env=env)
        assert r.returncode == 1
        assert r.stderr.strip() == f"copy_tasks {step}: FAILED: {text_message(4, 0)}"
    assert pg_tasks(server) == []


# ---------- logins ----------

def test_copy_without_app_login_fails_clearly(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    r = run(server, "copy", path, env=server.env(migration=True))
    assert r.returncode == 1
    assert "Missing database settings: DB_APP_USER, DB_APP_PASSWORD" in r.stderr
    assert pg_tasks(server) == []


def test_verify_without_app_login_fails_clearly(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    r = run(server, "verify", path, env=server.env(migration=True))
    assert r.returncode == 1
    assert "Missing database settings: DB_APP_USER, DB_APP_PASSWORD" in r.stderr


def test_move_id_counter_without_migration_login_fails_clearly(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    assert run(server, "copy", path).returncode == 0
    r = run(server, "move-id-counter", env=server.env(app=True))
    assert r.returncode == 1
    assert "Missing database settings: DB_MIGRATION_USER, DB_MIGRATION_PASSWORD" in r.stderr
    assert next_id(server) == 1


def test_move_id_counter_as_app_user_is_refused(server, tmp_path):
    """The app user's login put into the migration settings: Postgres refuses the counter change."""
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    assert run(server, "copy", path).returncode == 0
    env = server.env() | {"DB_MIGRATION_USER": server.app_user, "DB_MIGRATION_PASSWORD": server.app_password}
    r = run(server, "move-id-counter", env=env)
    assert r.returncode == 1
    assert "permission denied" in r.stderr
    assert next_id(server) == 1


def test_missing_location_settings_fail_clearly(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    env = {k: v for k, v in server.env(app=True).items() if k != "DB_HOST"}
    r = run(server, "copy", path, env=env)
    assert r.returncode == 1
    assert "DB_HOST" in r.stderr
    assert pg_tasks(server) == []


def test_bad_port_fails_clearly(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    r = run(server, "copy", path, env=server.env(app=True) | {"DB_PORT": "5432; DROP TABLE tasks"})
    assert r.returncode == 1
    assert "DB_PORT" in r.stderr
    assert pg_tasks(server) == []


def test_wrong_password_fails_without_showing_it(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    wrong = distinctive_password()
    r = run(server, "copy", path, env=server.env(app=True) | {"DB_APP_PASSWORD": wrong})
    assert r.returncode == 1
    assert "Could not connect" in r.stderr
    assert_no_password(r.stdout + r.stderr, wrong)
    assert pg_tasks(server) == []


@pytest.mark.parametrize("step", ["copy", "verify"])
def test_superuser_is_refused_as_app_login(server, tmp_path, step):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    env = server.env() | {"DB_APP_USER": server.superuser, "DB_APP_PASSWORD": server.superuser_password}
    r = run(server, step, path, env=env)
    assert r.returncode == 1
    assert "superuser" in r.stderr
    assert pg_tasks(server) == []


def test_superuser_is_refused_as_migration_login(server, tmp_path):
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    assert run(server, "copy", path).returncode == 0
    env = server.env() | {"DB_MIGRATION_USER": server.superuser, "DB_MIGRATION_PASSWORD": server.superuser_password}
    r = run(server, "move-id-counter", env=env)
    assert r.returncode == 1
    assert "superuser" in r.stderr
    assert next_id(server) == 1


def test_output_has_no_task_text_on_success_or_failure(server, tmp_path):
    """run() checks every step's output for MARK; this runs every step down every path once."""
    path = make_sqlite(tmp_path / "t.db", SAMPLE)
    run(server, "verify", path)      # fails: counts differ
    run(server, "copy", path)        # works
    run(server, "verify", path)      # fails: counter behind
    run(server, "copy", path)        # fails: not empty
    run(server, "move-id-counter")
    with server.connect("app") as conn:
        conn.execute("UPDATE tasks SET text = %s WHERE id = 1", (MARK + " changed",))
    r = run(server, "verify", path)  # fails: task 1 differs
    assert r.returncode == 1

