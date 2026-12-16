"""Tests for the "delete a task" feature (SPEC.md section 1: delete a task, browser popup asks
"Are you sure?" first). The popup itself is browser-side and is tested in tests/test_browser.py;
these tests cover the server route, the database, and the HTML the page sends.

Every test starts with an empty tasks table in the throwaway Postgres (see tests/conftest.py).
"""
import re
from html.parser import HTMLParser

import pytest
from tests.helpers import AuthedClient as TestClient

from app import db
from tests.fake_directory import ZEKE
from app.main import ID_MAX, app

CONFIRM = "return confirm('Are you sure?')"


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, text, notes=""):
    r = client.post("/tasks", data={"text": text, "notes": notes}, follow_redirects=False)
    assert r.status_code == 303
    return next(t["id"] for t in reversed(db.list_tasks(ZEKE)) if t["text"] == text)


def delete(client, task_id):
    return client.post(f"/tasks/{task_id}/delete", follow_redirects=False)


def state():
    return [(t["id"], t["text"], t["notes"], t["done"]) for t in db.list_tasks(ZEKE)]


def assert_redirect(r):
    assert r.status_code == 303
    assert r.headers["location"] == "/"


class _Attrs(HTMLParser):
    """Collects every on...= attribute and every <script> tag (with its attributes and any code
    written inside it) on real HTML tags (escaped task text is not a tag)."""

    def __init__(self):
        super().__init__()
        self.handlers = []
        self.scripts = []
        self._in_script = False

    def handle_starttag(self, tag, attrs):
        self.handlers += [(tag, k, v) for k, v in attrs if k.startswith("on")]
        if tag == "script":
            self.scripts.append([dict(attrs), ""])
            self._in_script = True

    def handle_endtag(self, tag):
        if tag == "script":
            self._in_script = False

    def handle_data(self, data):
        if self._in_script:
            self.scripts[-1][1] += data


def event_handlers(page):
    p = _Attrs()
    p.feed(page)
    return p.handlers


def section(page, ul_id):
    m = re.search(rf'<ul id="{ul_id}">(.*?)</ul>', page, re.S)
    return m.group(1) if m else ""


# ---------- normal case ----------

def test_delete_open_task(client):
    a = add(client, "keep me", "k")
    b = add(client, "remove me", "r")
    assert_redirect(delete(client, b))
    assert state() == [(a, "keep me", "k", False)]
    page = client.get("/").text
    assert "remove me" not in page
    assert "keep me" in section(page, "tasks")
    assert 'role="alert"' not in page


def test_delete_completed_task(client):
    a = add(client, "open one")
    b = add(client, "finished one")
    client.post(f"/tasks/{b}/done", follow_redirects=False)
    assert_redirect(delete(client, b))
    assert state() == [(a, "open one", "", False)]
    page = client.get("/").text
    assert "finished one" not in page
    assert 'id="completed"' not in page
    assert "No completed tasks." in page


def test_delete_last_task_shows_empty_message(client):
    tid = add(client, "only")
    assert_redirect(delete(client, tid))
    assert db.list_tasks(ZEKE) == []
    page = client.get("/").text
    assert "No tasks yet." in page
    assert "No completed tasks." in page


def test_follow_redirect_lands_on_index(client):
    tid = add(client, "bye")
    r = client.post(f"/tasks/{tid}/delete")
    assert r.status_code == 200
    assert "bye" not in r.text
    assert "No tasks yet." in r.text


def test_delete_is_permanent_across_restart():
    with TestClient(app) as c1:
        a = add(c1, "gone for good")
        b = add(c1, "survives")
        assert_redirect(delete(c1, a))
    with TestClient(app) as c2:
        page = c2.get("/").text
        assert "gone for good" not in page
        assert "survives" in page
    assert state() == [(b, "survives", "", False)]


def test_deleted_row_removed_from_database(postgres):
    with TestClient(app) as c:
        tid = add(c, "on disk")
        assert_redirect(delete(c, tid))
    with postgres.connect("migration") as conn:
        rows = conn.execute("SELECT * FROM tasks").fetchall()
    assert rows == []


def test_deleted_id_is_not_reused(client):
    """The id counter never goes back: a new task never takes a deleted task's id, so an old page's buttons can't hit it."""
    old = add(client, "old")
    delete(client, old)
    new = add(client, "new")
    assert new != old


# ---------- task that doesn't exist ----------

def test_delete_twice_second_is_404(client):
    tid = add(client, "once")
    keep = add(client, "other")
    assert_redirect(delete(client, tid))
    r = delete(client, tid)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert "doesn&#39;t exist" in r.text
    assert "other" in r.text
    assert state() == [(keep, "other", "", False)]


def test_nonexistent_id_returns_404(client):
    tid = add(client, "real one")
    before = state()
    r = delete(client, tid + 999)
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert state() == before


def test_nonexistent_on_empty_db(client):
    r = delete(client, 1)
    assert r.status_code == 404
    assert db.list_tasks(ZEKE) == []


def test_max_id_nonexistent_is_404(client):
    add(client, "x")
    before = state()
    r = delete(client, ID_MAX)
    assert r.status_code == 404
    assert state() == before


def test_404_alert_not_shown_on_next_page_load(client):
    delete(client, 42)
    assert 'role="alert"' not in client.get("/").text


# ---------- bad ids ----------

BAD_IDS = [
    "0", "-1", "-9223372036854775808", "abc", "1.5", "1e3", "0x1", "one",
    str(2**63), str(2**64), "9" * 400,
    "1%20OR%201=1", "1;DROP TABLE tasks", "1'%20OR%20'1'='1", "1);DELETE FROM tasks;--", "%27",
    "*", "%2A", "..", "%2e%2e", "..%2F..%2Fetc%2Fpasswd", "%2F", "1%2F2",
    "null", "true", "[1]", "%00", "1%00", "1,2",
]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_bad_ids_delete_nothing(client, bad):
    a = add(client, "first")
    b = add(client, "second")
    client.post(f"/tasks/{b}/done", follow_redirects=False)
    before = state()
    r = client.post(f"/tasks/{bad}/delete", follow_redirects=False)
    assert r.status_code in (404, 422), (bad, r.status_code)
    assert state() == before == [(a, "first", "", False), (b, "second", "", True)]


@pytest.mark.parametrize("bad", ["0", "-1", str(2**63), str(10**30), "abc", "1.5"])
def test_out_of_range_and_non_int_are_422(client, bad):
    add(client, "only")
    before = state()
    r = client.post(f"/tasks/{bad}/delete", follow_redirects=False)
    assert r.status_code == 422
    assert state() == before


def test_empty_id_rejected(client):
    add(client, "only")
    r = client.post("/tasks//delete", follow_redirects=False)
    assert r.status_code in (404, 422)
    assert len(db.list_tasks(ZEKE)) == 1


def test_body_cannot_change_which_task_is_deleted(client):
    a = add(client, "target")
    b = add(client, "bystander")
    r = client.post(f"/tasks/{a}/delete", data={"task_id": str(b), "id": str(b)}, follow_redirects=False)
    assert_redirect(r)
    assert state() == [(b, "bystander", "", False)]


@pytest.mark.parametrize("method", ["GET", "PUT", "DELETE", "PATCH"])
def test_other_methods_not_allowed(client, method):
    """Only POST deletes, so following a link or loading a URL can never delete a task."""
    tid = add(client, "x")
    before = state()
    r = client.request(method, f"/tasks/{tid}/delete", follow_redirects=False)
    assert r.status_code == 405
    assert state() == before


# ---------- the page ----------

def test_every_task_has_a_delete_form_with_popup(client):
    a = add(client, "open task")
    b = add(client, "done task")
    client.post(f"/tasks/{b}/done", follow_redirects=False)
    page = client.get("/").text
    for tid, ul in ((a, "tasks"), (b, "completed")):
        form = f'<form method="post" action="/tasks/{tid}/delete" onsubmit="{CONFIRM}">'
        assert form in section(page, ul)
    assert page.count(">Delete</button>") == 2


REORDER_SCRIPT = [[{"src": "/static/reorder.js", "defer": None}, ""]]


def page_scripts(page):
    p = _Attrs()
    p.feed(page)
    return p.scripts


def test_only_javascript_is_the_delete_popup_and_reorder_file(client):
    """The only JavaScript: the delete confirm (inline) and the drag-and-drop file
    app/static/reorder.js, loaded once, with no code written into the page itself."""
    a = add(client, "<script>alert(1)</script>", '" onsubmit="alert(2)')
    add(client, "plain")
    client.post(f"/tasks/{a}/done", follow_redirects=False)
    for page in (client.get("/").text, delete(client, 999).text):
        assert page_scripts(page) == REORDER_SCRIPT
        assert page.lower().count("<script") == 1  # the escaped task text is not a tag
        assert event_handlers(page) == [("form", "onsubmit", CONFIRM)] * 2


def test_html_escaped_after_delete_and_on_404(client):
    a = add(client, "<img src=x onerror=alert(1)>", "<b>x</b>")
    b = add(client, "to delete")
    delete(client, b)
    page = client.get("/").text
    assert "<img" not in page and "<b>x</b>" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page
    r = delete(client, b)
    assert r.status_code == 404
    assert "<img" not in r.text
    assert state() == [(a, "<img src=x onerror=alert(1)>", "<b>x</b>", False)]


# ---------- db layer directly ----------

def test_db_delete_returns_false_for_missing():
    assert db.delete_task(ZEKE, 1) is False
    assert db.delete_task(ZEKE, ID_MAX) is False


def test_db_delete_removes_only_that_row():
    db.add_task(ZEKE, "a", "")
    db.add_task(ZEKE, "b", "")
    assert db.delete_task(ZEKE, 1) is True
    assert [t["text"] for t in db.list_tasks(ZEKE)] == ["b"]
    assert db.delete_task(ZEKE, 1) is False
