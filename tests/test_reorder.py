"""Tests for the "reorder tasks by drag-and-drop" feature (SPEC.md section 1). The dragging itself
happens in the browser and is tested in tests/test_browser.py; these tests cover the server route,
the database, and the HTML the page sends.

Every test runs against its own temporary database (see tests/conftest.py).
"""
import sqlite3
from contextlib import closing

import pytest
from fastapi.testclient import TestClient

from app import db
from app.main import ID_MAX, app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, text):
    r = client.post("/tasks", data={"text": text}, follow_redirects=False)
    assert r.status_code == 303
    return next(t["id"] for t in reversed(db.list_tasks()) if t["text"] == text)


def done(client, task_id):
    assert client.post(f"/tasks/{task_id}/done", follow_redirects=False).status_code == 303


def reorder(client, ids):
    return client.post("/tasks/reorder", json={"ids": ids})


def open_order():
    return [t["text"] for t in db.list_tasks() if not t["done"]]


def done_order():
    return [t["text"] for t in db.list_tasks() if t["done"]]


@pytest.fixture
def three_open_tasks(client):
    """Three open tasks a, b, c (in that order); returns their ids."""
    return [add(client, t) for t in "abc"]


# ---------- valid order ----------

def test_reorder_saves_new_order(client, three_open_tasks):
    a, b, c = three_open_tasks
    r = reorder(client, [c, a, b])
    assert r.status_code == 204
    assert r.content == b""
    assert open_order() == ["c", "a", "b"]


def test_page_shows_saved_order(client, three_open_tasks):
    a, b, c = three_open_tasks
    reorder(client, [b, c, a])
    page = client.get("/").text
    assert page.index(">b</strong>") < page.index(">c</strong>") < page.index(">a</strong>")


def test_same_order_is_accepted(client, three_open_tasks):
    assert reorder(client, three_open_tasks).status_code == 204
    assert open_order() == ["a", "b", "c"]


def test_reorder_again(client, three_open_tasks):
    a, b, c = three_open_tasks
    reorder(client, [c, b, a])
    reorder(client, [b, a, c])
    assert open_order() == ["b", "a", "c"]


def test_new_task_goes_to_bottom_after_reorder(client, three_open_tasks):
    a, b, c = three_open_tasks
    reorder(client, [c, b, a])
    add(client, "d")
    assert open_order() == ["c", "b", "a", "d"]


def test_order_survives_restart(client, three_open_tasks):
    """A new app start (new TestClient, new database connections) still shows the saved order."""
    a, b, c = three_open_tasks
    reorder(client, [c, a, b])
    with TestClient(app) as fresh:
        page = fresh.get("/").text
    assert page.index(">c</strong>") < page.index(">a</strong>") < page.index(">b</strong>")


def test_completed_tasks_not_needed_and_untouched(client, three_open_tasks):
    a, b, c = three_open_tasks
    x = add(client, "x")
    y = add(client, "y")
    done(client, x)
    done(client, y)
    assert reorder(client, [c, b, a]).status_code == 204
    assert open_order() == ["c", "b", "a"]
    assert done_order() == ["x", "y"]


def test_single_task(client):
    a = add(client, "only")
    assert reorder(client, [a]).status_code == 204


def test_empty_order_when_no_open_tasks(client):
    assert reorder(client, []).status_code == 204
    a = add(client, "done one")
    done(client, a)
    assert reorder(client, []).status_code == 204
    assert done_order() == ["done one"]


def test_mark_not_done_returns_task_to_its_place(client, three_open_tasks):
    """A task that is marked done and back keeps its place in the order."""
    a, b, c = three_open_tasks
    reorder(client, [c, a, b])
    done(client, a)
    assert client.post(f"/tasks/{a}/not-done", follow_redirects=False).status_code == 303
    assert open_order() == ["c", "a", "b"]


# ---------- missing / extra / duplicate / completed ids ----------

def assert_refused(r, before):
    assert r.status_code == 422
    assert db.list_tasks() == before  # nothing changed


@pytest.mark.parametrize(
    "make_ids",
    [
        pytest.param(lambda a, b, c: [c, a], id="missing-one"),
        pytest.param(lambda a, b, c: [], id="missing-all"),
        pytest.param(lambda a, b, c: [c, a, b, 999], id="extra-unknown-id"),
        pytest.param(lambda a, b, c: [c, a, 999], id="one-swapped-for-unknown"),
        pytest.param(lambda a, b, c: [c, a, b, b], id="duplicate"),
        pytest.param(lambda a, b, c: [c, c, a], id="duplicate-instead-of-missing"),
        pytest.param(lambda a, b, c: [a, a, a], id="all-the-same"),
    ],
)
def test_mismatched_order_is_refused(client, three_open_tasks, make_ids):
    a, b, c = three_open_tasks
    reorder(client, [b, a, c])
    before = db.list_tasks()
    r = reorder(client, make_ids(a, b, c))
    assert_refused(r, before)
    assert r.headers["content-type"].startswith("text/plain")
    assert "doesn't match the open tasks" in r.text


def test_completed_task_id_is_refused(client, three_open_tasks):
    a, b, c = three_open_tasks
    x = add(client, "x")
    done(client, x)
    before = db.list_tasks()
    assert_refused(reorder(client, [c, b, a, x]), before)
    assert_refused(reorder(client, [c, b, x]), before)


def test_deleted_task_id_is_refused(client, three_open_tasks):
    """An order sent from an old page that still lists a deleted task."""
    a, b, c = three_open_tasks
    assert client.post(f"/tasks/{b}/delete", follow_redirects=False).status_code == 303
    before = db.list_tasks()
    assert_refused(reorder(client, [c, b, a]), before)
    assert reorder(client, [c, a]).status_code == 204


def test_ids_when_no_tasks_exist(client):
    assert_refused(reorder(client, [1]), [])


# ---------- bad ids and bad shapes ----------

@pytest.mark.parametrize(
    "bad_id",
    [0, -1, ID_MAX + 1, 2**64, "1", "a", "", None, True, False, 1.0, 1.5, [1], {"id": 1}],
    ids=repr,
)
def test_bad_id_is_refused(client, three_open_tasks, bad_id):
    """Ids must be whole numbers from 1 to the largest id SQLite can store. Text like "1",
    true/false, decimals, and empty values are refused, not converted."""
    a, b, c = three_open_tasks
    before = db.list_tasks()
    assert_refused(reorder(client, [a, b, c, bad_id]), before)
    assert_refused(reorder(client, [bad_id, b, c]), before)


@pytest.mark.parametrize(
    "body",
    [{}, {"ids": None}, {"ids": "1,2,3"}, {"ids": 1}, {"ids": {"0": 1}}, [1, 2, 3], {"order": [1, 2, 3]}, None, "x"],
    ids=repr,
)
def test_bad_body_shape_is_refused(client, three_open_tasks, body):
    before = db.list_tasks()
    assert_refused(client.post("/tasks/reorder", json=body), before)


def test_sql_in_ids_is_refused_and_harmless(client, three_open_tasks):
    before = db.list_tasks()
    assert_refused(reorder(client, ["1; DROP TABLE tasks"]), before)
    assert_refused(reorder(client, ["1) OR 1=1 --"]), before)
    assert len(db.list_tasks()) == 3


def test_not_json_is_refused(client, three_open_tasks):
    """Only a JSON body is accepted; form data and other body types are refused.
    (Full CSRF protection is planned for v2, per SPEC.md section 2.)"""
    a, b, c = three_open_tasks
    before = db.list_tasks()
    ids = f'{{"ids": [{c}, {b}, {a}]}}'
    assert_refused(client.post("/tasks/reorder", data={"ids": [str(c), str(b), str(a)]}), before)
    assert_refused(client.post("/tasks/reorder", content=ids, headers={"content-type": "text/plain"}), before)
    assert_refused(
        client.post("/tasks/reorder", content=ids, headers={"content-type": "application/x-www-form-urlencoded"}),
        before,
    )
    assert_refused(client.post("/tasks/reorder", content="{not json", headers={"content-type": "application/json"}), before)


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
def test_other_methods_not_allowed(client, three_open_tasks, method):
    before = db.list_tasks()
    r = client.request(method, "/tasks/reorder")
    assert r.status_code == 405
    assert db.list_tasks() == before


# ---------- the page ----------

def test_open_tasks_are_draggable_with_their_ids(client, three_open_tasks):
    a, b, c = three_open_tasks
    x = add(client, "x")
    done(client, x)
    page = client.get("/").text
    for tid in three_open_tasks:
        assert f'<li draggable="true" data-id="{tid}">' in page
    assert page.count('draggable="true"') == 3  # completed tasks are not draggable


def test_script_file_is_served(client):
    r = client.get("/static/reorder.js")
    assert r.status_code == 200
    assert "javascript" in r.headers["content-type"]
    assert "/tasks/reorder" in r.text


# ---------- db layer directly ----------

def test_db_reorder_returns_false_and_changes_nothing():
    db.add_task("a", "")
    db.add_task("b", "")
    before = db.list_tasks()
    assert db.reorder_open_tasks([1]) is False
    assert db.reorder_open_tasks([1, 2, 2]) is False
    assert db.reorder_open_tasks([2, 1, 3]) is False
    assert db.list_tasks() == before
    assert db.reorder_open_tasks([2, 1]) is True
    assert [t["text"] for t in db.list_tasks()] == ["b", "a"]


def test_old_database_gets_position_column(tmp_path):
    """A database made before "reorder" existed gets the new column on startup, and its tasks
    keep the order they were added in."""
    path = tmp_path / "test.db"
    path.unlink()
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE tasks (id INTEGER PRIMARY KEY AUTOINCREMENT, text TEXT NOT NULL,"
            " notes TEXT NOT NULL DEFAULT '', done INTEGER NOT NULL DEFAULT 0)"
        )
        conn.executemany("INSERT INTO tasks (text, done) VALUES (?, ?)", [("old1", 0), ("old2", 1), ("old3", 0)])
    db.init_db()
    db.init_db()  # running startup twice is harmless
    assert [t["text"] for t in db.list_tasks()] == ["old1", "old2", "old3"]
    db.add_task("new", "")
    assert open_order() == ["old1", "old3", "new"]
    assert db.reorder_open_tasks([4, 3, 1]) is True
    assert open_order() == ["new", "old3", "old1"]
    assert done_order() == ["old2"]
