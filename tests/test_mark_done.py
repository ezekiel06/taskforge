"""Tests for the "mark done / not done" feature (SPEC.md section 1: mark a task done / not done,
done tasks move to a separate "Completed" list; tasks survive a restart).

Every test starts with an empty tasks table in the throwaway Postgres (see tests/conftest.py).
"""
import re

import pytest
from tests.helpers import AuthedClient as TestClient

from app import db
from tests.fake_directory import ZEKE
from app.main import ID_MAX, app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, text, notes=""):
    r = client.post("/tasks", data={"text": text, "notes": notes}, follow_redirects=False)
    assert r.status_code == 303
    return next(t["id"] for t in reversed(db.list_tasks(ZEKE)) if t["text"] == text)


def done(client, task_id):
    return client.post(f"/tasks/{task_id}/done", follow_redirects=False)


def undone(client, task_id):
    return client.post(f"/tasks/{task_id}/not-done", follow_redirects=False)


def section(page, ul_id):
    """Inner HTML of <ul id="..."> or '' if that list is not on the page."""
    m = re.search(rf'<ul id="{ul_id}">(.*?)</ul>', page, re.S)
    return m.group(1) if m else ""


def open_section(page):
    return section(page, "tasks")


def completed_section(page):
    return section(page, "completed")


def state():
    return [(t["id"], t["text"], t["notes"], t["done"]) for t in db.list_tasks(ZEKE)]


def assert_redirect(r):
    assert r.status_code == 303
    assert r.headers["location"] == "/"


# ---------- normal case ----------

def test_new_task_starts_not_done(client):
    tid = add(client, "fresh")
    assert db.list_tasks(ZEKE)[0]["done"] is False
    page = client.get("/").text
    assert "fresh" in open_section(page)
    assert completed_section(page) == ""
    assert "No completed tasks." in page
    assert f'action="/tasks/{tid}/done"' in page


def test_mark_done_moves_to_completed(client):
    tid = add(client, "Buy milk", "2 litres")
    assert_redirect(done(client, tid))
    assert db.list_tasks(ZEKE)[0]["done"] is True
    page = client.get("/").text
    assert "Buy milk" in completed_section(page)
    assert "2 litres" in completed_section(page)
    assert "Buy milk" not in open_section(page)
    assert 'id="tasks"' not in page
    assert "All tasks are done." in page
    assert f'action="/tasks/{tid}/not-done"' in page
    assert f'action="/tasks/{tid}/done"' not in page
    assert 'role="alert"' not in page
    # The Completed list sits under the "Completed" heading.
    assert page.index("<h2>Completed</h2>") < page.index('<ul id="completed">')


def test_mark_not_done_moves_back(client):
    tid = add(client, "Walk dog")
    assert_redirect(done(client, tid))
    assert_redirect(undone(client, tid))
    assert db.list_tasks(ZEKE)[0]["done"] is False
    page = client.get("/").text
    assert "Walk dog" in open_section(page)
    assert completed_section(page) == ""
    assert "No completed tasks." in page
    assert f'action="/tasks/{tid}/done"' in page


def test_other_tasks_unaffected(client):
    a = add(client, "task alpha", "na")
    b = add(client, "task bravo", "nb")
    c = add(client, "task charlie", "nc")
    assert_redirect(done(client, b))
    tasks = {t["id"]: t for t in db.list_tasks(ZEKE)}
    assert tasks[a]["done"] is False and tasks[c]["done"] is False
    assert tasks[b]["done"] is True
    assert [(t["text"], t["notes"]) for t in db.list_tasks(ZEKE)] == [
        ("task alpha", "na"), ("task bravo", "nb"), ("task charlie", "nc")
    ]
    page = client.get("/").text
    opens, comp = open_section(page), completed_section(page)
    assert "task alpha" in opens and "task charlie" in opens and "task bravo" not in opens
    assert "task bravo" in comp and "task alpha" not in comp and "task charlie" not in comp
    # Order of remaining open tasks preserved.
    assert opens.index("task alpha") < opens.index("task charlie")


def test_follow_redirect_lands_on_index(client):
    tid = add(client, "follow me")
    r = client.post(f"/tasks/{tid}/done")
    assert r.status_code == 200
    assert "follow me" in completed_section(r.text)


def test_all_done_then_all_undone(client):
    ids = [add(client, f"item {i}") for i in range(3)]
    for i in ids:
        assert_redirect(done(client, i))
    page = client.get("/").text
    assert all(f"item {i}" in completed_section(page) for i in range(3))
    assert "All tasks are done." in page
    for i in ids:
        assert_redirect(undone(client, i))
    page = client.get("/").text
    assert all(f"item {i}" in open_section(page) for i in range(3))
    assert "No completed tasks." in page


def test_mark_done_does_not_change_text_or_notes(client):
    tid = add(client, "keep me", "keep notes")
    done(client, tid)
    undone(client, tid)
    assert state() == [(tid, "keep me", "keep notes", False)]


# ---------- toggling / idempotence ----------

def test_toggle_many_times(client):
    tid = add(client, "toggler")
    other = add(client, "bystander")
    for _ in range(25):
        assert_redirect(done(client, tid))
        assert db.list_tasks(ZEKE)[0]["done"] is True
        assert_redirect(undone(client, tid))
        assert db.list_tasks(ZEKE)[0]["done"] is False
    assert_redirect(done(client, tid))
    page = client.get("/").text
    assert "toggler" in completed_section(page)
    assert "bystander" in open_section(page)
    assert len(db.list_tasks(ZEKE)) == 2
    assert {t["id"]: t["done"] for t in db.list_tasks(ZEKE)} == {tid: True, other: False}


def test_mark_done_twice_is_idempotent(client):
    tid = add(client, "twice done")
    assert_redirect(done(client, tid))
    assert_redirect(done(client, tid))
    assert state() == [(tid, "twice done", "", True)]
    assert "twice done" in completed_section(client.get("/").text)


def test_mark_not_done_twice_is_idempotent(client):
    tid = add(client, "twice undone")
    # Never done, then undone twice.
    assert_redirect(undone(client, tid))
    assert_redirect(undone(client, tid))
    assert state() == [(tid, "twice undone", "", False)]
    assert "twice undone" in open_section(client.get("/").text)


# ---------- task that doesn't exist ----------

@pytest.mark.parametrize("action", ["done", "not-done"])
def test_nonexistent_id_returns_404_with_alert(client, action):
    tid = add(client, "real one")
    before = state()
    r = client.post(f"/tasks/{tid + 999}/{action}", follow_redirects=False)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert "doesn&#39;t exist" in r.text or "doesn't exist" in r.text
    assert "real one" in r.text  # page still rendered with real tasks
    assert state() == before


@pytest.mark.parametrize("action", ["done", "not-done"])
def test_nonexistent_id_on_empty_db(client, action):
    r = client.post(f"/tasks/1/{action}", follow_redirects=False)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert db.list_tasks(ZEKE) == []


@pytest.mark.parametrize("action", ["done", "not-done"])
def test_max_id_nonexistent_is_404(client, action):
    add(client, "x")
    before = state()
    r = client.post(f"/tasks/{ID_MAX}/{action}", follow_redirects=False)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert state() == before


@pytest.mark.parametrize("action", ["done", "not-done"])
def test_task_removed_via_sql_then_marked(client, action, postgres):
    gone = add(client, "to be removed")
    keep = add(client, "stays")
    with postgres.connect("app") as conn:
        conn.execute("DELETE FROM tasks WHERE id = %s", (gone,))
    before = state()
    r = client.post(f"/tasks/{gone}/{action}", follow_redirects=False)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert "to be removed" not in r.text
    assert "stays" in r.text
    assert state() == before == [(keep, "stays", "", False)]


def test_404_alert_not_shown_on_next_page_load(client):
    client.post("/tasks/42/done", follow_redirects=False)
    assert 'role="alert"' not in client.get("/").text


# ---------- bad ids ----------

BAD_IDS = [
    "0",
    "-1",
    "-9223372036854775808",
    "abc",
    "1.5",
    "1e3",
    "0x1",
    "one",
    str(2**63),
    str(2**64),
    "9" * 400,
    "1%20OR%201=1",
    "1;DROP TABLE tasks",
    "1'%20OR%20'1'='1",
    "1);DELETE FROM tasks;--",
    "%27",
    "..",
    "%2e%2e",
    "..%2F..%2Fetc%2Fpasswd",
    "%2F",
    "1%2F2",
    "null",
    "true",
    "[1]",
    "%00",
    "1%00",
]


@pytest.mark.parametrize("action", ["done", "not-done"])
@pytest.mark.parametrize("bad", BAD_IDS)
def test_bad_ids_rejected_without_change(client, bad, action):
    a = add(client, "first")
    b = add(client, "second")
    done(client, b)
    before = state()
    r = client.post(f"/tasks/{bad}/{action}", follow_redirects=False)
    assert r.status_code in (404, 422), (bad, r.status_code)
    assert state() == before
    assert state() == [(a, "first", "", False), (b, "second", "", True)]


@pytest.mark.parametrize("action", ["done", "not-done"])
@pytest.mark.parametrize("bad", ["0", "-1", "-5", str(2**63), str(10**30), "abc", "1.5"])
def test_numeric_out_of_range_and_non_int_are_422(client, bad, action):
    add(client, "only")
    before = state()
    r = client.post(f"/tasks/{bad}/{action}", follow_redirects=False)
    assert r.status_code == 422
    assert state() == before


@pytest.mark.parametrize("action", ["done", "not-done"])
def test_empty_id_rejected(client, action):
    add(client, "only")
    before = state()
    r = client.post(f"/tasks//{action}", follow_redirects=False)
    assert r.status_code in (404, 422)
    assert state() == before


def test_sql_injection_id_does_not_drop_table(client):
    add(client, "survivor")
    for payload in ["1;DROP TABLE tasks", "1);DELETE FROM tasks;--", "1 OR 1=1"]:
        r = client.post(f"/tasks/{payload}/done", follow_redirects=False)
        assert r.status_code in (404, 422)
    assert [t["text"] for t in db.list_tasks(ZEKE)] == ["survivor"]
    assert db.list_tasks(ZEKE)[0]["done"] is False
    assert client.get("/").status_code == 200


def test_body_cannot_override_path_id(client):
    a = add(client, "target")
    b = add(client, "not target")
    r = client.post(f"/tasks/{a}/done", data={"task_id": str(b), "done": "0"}, follow_redirects=False)
    assert_redirect(r)
    assert {t["id"]: t["done"] for t in db.list_tasks(ZEKE)} == {a: True, b: False}


def test_unknown_action_is_not_found(client):
    tid = add(client, "x")
    r = client.post(f"/tasks/{tid}/toggle", follow_redirects=False)
    assert r.status_code in (404, 405)
    assert db.list_tasks(ZEKE)[0]["done"] is False


# ---------- wrong method ----------

@pytest.mark.parametrize("action", ["done", "not-done"])
@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
def test_other_methods_not_allowed(client, action, method):
    tid = add(client, "x")
    if action == "not-done":
        done(client, tid)
    before = state()
    r = client.request(method, f"/tasks/{tid}/{action}", follow_redirects=False)
    assert r.status_code == 405
    assert state() == before


# ---------- HTML / script injection ----------

XSS_TEXT = "<script>alert('x')</script>"
XSS_NOTES = '<img src=x onerror="alert(1)"><b>bold</b>'


def test_html_escaped_in_completed_section(client):
    tid = add(client, XSS_TEXT, XSS_NOTES)
    assert_redirect(done(client, tid))
    page = client.get("/").text
    comp = completed_section(page)
    assert "&lt;script&gt;" in comp
    assert "&lt;img src=x onerror=" in comp
    assert "&lt;b&gt;bold&lt;/b&gt;" in comp
    assert "<script>" not in page
    assert "<img" not in page
    assert "<b>bold</b>" not in page
    t = db.list_tasks(ZEKE)[0]
    assert (t["text"], t["notes"]) == (XSS_TEXT, XSS_NOTES)


def test_html_escaped_on_404_rerender(client):
    tid = add(client, XSS_TEXT, XSS_NOTES)
    done(client, tid)
    r = client.post("/tasks/9999/done", follow_redirects=False)
    assert r.status_code == 404
    assert "<script>" not in r.text
    assert "<img" not in r.text
    assert "&lt;script&gt;" in completed_section(r.text)


def test_closing_tags_in_text_cannot_break_out_of_list(client):
    tid = add(client, "</s></li></ul><ul id=\"tasks\"><li>fake")
    done(client, tid)
    page = client.get("/").text
    assert page.count('<ul id="tasks">') == 0
    assert page.count('<ul id="completed">') == 1
    assert "&lt;/s&gt;&lt;/li&gt;&lt;/ul&gt;" in completed_section(page)


# ---------- persistence ----------

def test_done_state_persists_across_restart():
    with TestClient(app) as c1:
        a = add(c1, "persist done")
        b = add(c1, "persist open")
        assert_redirect(done(c1, a))
    with TestClient(app) as c2:
        page = c2.get("/").text
        assert "persist done" in completed_section(page)
        assert "persist open" in open_section(page)
        assert_redirect(undone(c2, a))
        assert_redirect(done(c2, b))
    with TestClient(app) as c3:
        page = c3.get("/").text
        assert "persist done" in open_section(page)
        assert "persist open" in completed_section(page)
    assert len(db.list_tasks(ZEKE)) == 2


def test_done_written_to_database(postgres):
    with TestClient(app) as c:
        tid = add(c, "on disk")
        done(c, tid)
    with postgres.connect("migration") as conn:
        rows = conn.execute("SELECT text, done FROM tasks").fetchall()
    assert rows == [("on disk", True)]


# ---------- no JavaScript for mark done ----------

def test_page_has_no_script_tags_except_reorder_file(client):
    """Mark done is plain forms. The one script tag on the page is the drag-and-drop file."""
    a = add(client, "one")
    add(client, "two")
    done(client, a)
    for page in (client.get("/").text, client.post("/tasks/999/done", follow_redirects=False).text):
        assert page.lower().count("<script") == 1
        assert '<script src="/static/reorder.js" defer></script>' in page
        assert "onclick" not in page.lower()


def test_buttons_are_plain_post_forms(client):
    a = add(client, "one")
    b = add(client, "two")
    done(client, a)
    page = client.get("/").text
    assert f'<form method="post" action="/tasks/{b}/done">' in page
    assert f'<form method="post" action="/tasks/{a}/not-done">' in page


# ---------- db layer directly ----------

def test_set_done_returns_false_for_missing():
    assert db.set_done(ZEKE, 1, True) is False
    assert db.set_done(ZEKE, ID_MAX, False) is False


def test_set_done_returns_true_and_updates():
    db.add_task(ZEKE, "direct", "")
    assert db.set_done(ZEKE, 1, True) is True
    assert db.list_tasks(ZEKE)[0]["done"] is True
    assert db.set_done(ZEKE, 1, True) is True  # same value again still counts as found
    assert db.set_done(ZEKE, 1, False) is True
    assert db.list_tasks(ZEKE)[0]["done"] is False
