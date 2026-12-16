"""Tests for the "edit a task" feature (SPEC.md section 1: edit a task's text and notes).

Any task (open or completed) has an Edit button that opens a separate edit page with its text and
notes filled in. Save updates the task; Cancel goes back with no change. Validation and length
limits are the same as adding a task. No JavaScript. Browser tests are in tests/test_browser.py.

Every test starts with an empty tasks table in the throwaway Postgres (see tests/conftest.py).
"""
import re
from html.parser import HTMLParser

import pytest
from tests.helpers import AuthedClient as TestClient

from app import db
from tests.fake_directory import ZEKE
from app.main import ID_MAX, NOTES_MAX, TEXT_MAX, app

TEXT_ERROR = f"Task text is required and must be 1-{TEXT_MAX} characters."
NOTES_ERROR = f"Notes can be up to {NOTES_MAX} characters."


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, text, notes=""):
    r = client.post("/tasks", data={"text": text, "notes": notes}, follow_redirects=False)
    assert r.status_code == 303
    return next(t["id"] for t in reversed(db.list_tasks(ZEKE)) if t["text"] == text)


def save(client, task_id, text=None, notes=None):
    data = {}
    if text is not None:
        data["text"] = text
    if notes is not None:
        data["notes"] = notes
    return client.post(f"/tasks/{task_id}/edit", data=data, follow_redirects=False)


def state():
    return [(t["id"], t["text"], t["notes"], t["done"]) for t in db.list_tasks(ZEKE)]


def assert_redirect(r):
    assert r.status_code == 303
    assert r.headers["location"] == "/"


class _Form(HTMLParser):
    """Reads the edit form: its action, the text input's value, the textarea's content,
    every inline on...= handler, and every link."""

    def __init__(self):
        super().__init__()
        self.forms, self.links, self.handlers = [], [], []
        self.text_value = None
        self.notes_value = None
        self._in_textarea = False

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.handlers += [(tag, k, v) for k, v in attrs if k.startswith("on")]
        if tag == "form":
            self.forms.append((a.get("method"), a.get("action")))
        elif tag == "a":
            self.links.append(a.get("href"))
        elif tag == "input" and a.get("name") == "text":
            self.text_value = a.get("value")
        elif tag == "textarea" and a.get("name") == "notes":
            self._in_textarea = True
            self.notes_value = ""

    def handle_endtag(self, tag):
        if tag == "textarea":
            self._in_textarea = False

    def handle_data(self, data):
        if self._in_textarea:
            self.notes_value += data


def parse(page):
    p = _Form()
    p.feed(page)
    p.close()
    return p


def section(page, ul_id):
    m = re.search(rf'<ul id="{ul_id}">(.*?)</ul>', page, re.S)
    return m.group(1) if m else ""


# ---------- the Edit button ----------

def test_every_task_has_an_edit_button(client):
    a = add(client, "open task")
    b = add(client, "done task")
    client.post(f"/tasks/{b}/done", follow_redirects=False)
    page = client.get("/").text
    for tid, ul in ((a, "tasks"), (b, "completed")):
        assert f'<form method="get" action="/tasks/{tid}/edit">' in section(page, ul)
    assert page.count(">Edit</button>") == 2


# ---------- the edit page ----------

@pytest.mark.parametrize("done", [False, True])
def test_edit_page_is_filled_in(client, done):
    tid = add(client, "Buy milk", "2 litres\nsemi-skimmed")
    if done:
        client.post(f"/tasks/{tid}/done", follow_redirects=False)
    r = client.get(f"/tasks/{tid}/edit")
    assert r.status_code == 200
    f = parse(r.text)
    assert f.forms == [("post", "/logout"), ("post", f"/tasks/{tid}/edit")]
    assert f.text_value == "Buy milk"
    assert f.notes_value == "2 litres\nsemi-skimmed"
    assert f.links == ["/"]  # Cancel
    assert ">Save</button>" in r.text
    assert 'role="alert"' not in r.text


def test_edit_page_has_same_limits_as_add(client):
    tid = add(client, "x")
    page = client.get(f"/tasks/{tid}/edit").text
    assert f'name="text" type="text" required maxlength="{TEXT_MAX}"' in page
    assert f'name="notes" maxlength="{NOTES_MAX}"' in page


def test_edit_page_has_no_javascript(client):
    tid = add(client, "<script>alert(1)</script>", '" onfocus="alert(2)')
    for page in (client.get(f"/tasks/{tid}/edit").text, save(client, tid, "").text):
        assert "<script" not in page.lower()
        assert parse(page).handlers == []


def test_edit_page_escapes_html(client):
    text = '"><script>alert(1)</script>'
    notes = "</textarea><img src=x onerror=alert(2)>"
    tid = add(client, text, notes)
    r = client.get(f"/tasks/{tid}/edit")
    assert "<script>" not in r.text and "<img" not in r.text
    f = parse(r.text)
    assert f.text_value == text  # shown as text in the box, exactly as typed
    assert f.notes_value == notes


def test_opening_edit_page_changes_nothing(client):
    tid = add(client, "x", "y")
    before = state()
    client.get(f"/tasks/{tid}/edit")
    assert state() == before


# ---------- saving ----------

def test_save_updates_text_and_notes(client):
    a = add(client, "old text", "old notes")
    b = add(client, "bystander", "untouched")
    assert_redirect(save(client, a, "new text", "new notes"))
    assert state() == [(a, "new text", "new notes", False), (b, "bystander", "untouched", False)]
    page = client.get("/").text
    assert "new text" in section(page, "tasks")
    assert "old text" not in page and "old notes" not in page


def test_save_completed_task_stays_completed(client):
    tid = add(client, "finished")
    client.post(f"/tasks/{tid}/done", follow_redirects=False)
    assert_redirect(save(client, tid, "finished, renamed", "added notes"))
    assert state() == [(tid, "finished, renamed", "added notes", True)]
    assert "finished, renamed" in section(client.get("/").text, "completed")


def test_save_unchanged_is_fine(client):
    tid = add(client, "same", "same notes")
    assert_redirect(save(client, tid, "same", "same notes"))
    assert state() == [(tid, "same", "same notes", False)]


def test_save_can_clear_notes(client):
    tid = add(client, "task", "notes to remove")
    assert_redirect(save(client, tid, "task", ""))
    assert state() == [(tid, "task", "", False)]


def test_save_without_notes_field_clears_notes(client):
    """Same as add: a missing notes field counts as empty notes."""
    tid = add(client, "task", "notes")
    assert_redirect(save(client, tid, "task"))
    assert state() == [(tid, "task", "", False)]


def test_save_trims_whitespace(client):
    tid = add(client, "x")
    assert_redirect(save(client, tid, "  padded  ", "\n notes \n"))
    assert state() == [(tid, "padded", "notes", False)]


def test_save_at_exact_limits(client):
    tid = add(client, "x")
    assert_redirect(save(client, tid, "t" * TEXT_MAX, "n" * NOTES_MAX))
    assert state() == [(tid, "t" * TEXT_MAX, "n" * NOTES_MAX, False)]


def test_save_one_char_text(client):
    tid = add(client, "x")
    assert_redirect(save(client, tid, "y"))
    assert state() == [(tid, "y", "", False)]


def test_save_unicode(client):
    tid = add(client, "x")
    assert_redirect(save(client, tid, "café ✓ 日本", "émoji 🎉"))
    assert state() == [(tid, "café ✓ 日本", "émoji 🎉", False)]


def test_save_keeps_id_and_order(client):
    a = add(client, "first")
    b = add(client, "second")
    assert_redirect(save(client, a, "first, edited"))
    assert [t["id"] for t in db.list_tasks(ZEKE)] == [a, b]


def test_save_follows_redirect_to_index(client):
    tid = add(client, "before")
    r = client.post(f"/tasks/{tid}/edit", data={"text": "after"})
    assert r.status_code == 200
    assert "after" in r.text and "before" not in r.text


def test_edit_survives_restart():
    with TestClient(app) as c1:
        tid = add(c1, "before restart")
        assert_redirect(save(c1, tid, "after restart", "kept"))
    with TestClient(app) as c2:
        assert "after restart" in c2.get("/").text
    assert state() == [(tid, "after restart", "kept", False)]


def test_saved_html_is_escaped_on_main_page(client):
    tid = add(client, "x")
    save(client, tid, "<img src=x onerror=alert(1)>", "<b>bold</b>")
    page = client.get("/").text
    assert "<img" not in page and "<b>bold</b>" not in page
    assert "&lt;img src=x onerror=alert(1)&gt;" in page


@pytest.mark.parametrize("payload", [
    "'; DROP TABLE tasks; --",
    "x' WHERE 1=1; --",
    "1); DELETE FROM tasks; --",
    "' OR '1'='1",
])
def test_sql_text_is_stored_as_plain_text(client, payload):
    a = add(client, "target")
    b = add(client, "bystander", "safe")
    assert_redirect(save(client, a, payload, payload))
    assert state() == [(a, payload, payload, False), (b, "bystander", "safe", False)]


def test_body_cannot_change_which_task_is_edited(client):
    a = add(client, "target")
    b = add(client, "bystander")
    r = client.post(f"/tasks/{a}/edit", data={"text": "edited", "id": str(b), "task_id": str(b)},
                    follow_redirects=False)
    assert_redirect(r)
    assert state() == [(a, "edited", "", False), (b, "bystander", "", False)]


def test_body_cannot_change_done(client):
    tid = add(client, "x")
    assert_redirect(client.post(f"/tasks/{tid}/edit", data={"text": "y", "done": "1"}, follow_redirects=False))
    assert state() == [(tid, "y", "", False)]


# ---------- bad input (same rules as add) ----------

@pytest.mark.parametrize("text", ["", " ", "   ", "\t\n ", None])
def test_blank_or_missing_text_rejected(client, text):
    tid = add(client, "original", "orig notes")
    before = state()
    r = save(client, tid, text, "new notes")
    assert r.status_code == 422
    assert TEXT_ERROR in r.text
    assert NOTES_ERROR not in r.text
    assert state() == before


def test_text_too_long_rejected(client):
    tid = add(client, "original")
    before = state()
    r = save(client, tid, "t" * (TEXT_MAX + 1))
    assert r.status_code == 422
    assert TEXT_ERROR in r.text
    assert state() == before


def test_notes_too_long_rejected(client):
    tid = add(client, "original", "orig")
    before = state()
    r = save(client, tid, "fine", "n" * (NOTES_MAX + 1))
    assert r.status_code == 422
    assert NOTES_ERROR in r.text
    assert TEXT_ERROR not in r.text
    assert state() == before


def test_both_bad_shows_both_errors(client):
    tid = add(client, "original")
    before = state()
    r = save(client, tid, "", "n" * (NOTES_MAX + 1))
    assert r.status_code == 422
    assert TEXT_ERROR in r.text and NOTES_ERROR in r.text
    assert state() == before


def test_rejected_save_reshows_edit_page_with_input(client):
    """A bad save stays on the edit page (not the main page) with what was typed, cut to the limits."""
    tid = add(client, "original", "orig")
    r = save(client, tid, "", "my new notes")
    assert r.status_code == 422
    assert 'role="alert"' in r.text
    f = parse(r.text)
    assert f.forms == [("post", "/logout"), ("post", f"/tasks/{tid}/edit")]
    assert f.text_value == ""
    assert f.notes_value == "my new notes"
    assert f.links == ["/"]

    r = save(client, tid, "t" * (TEXT_MAX + 50), "n" * (NOTES_MAX + 50))
    f = parse(r.text)
    assert f.text_value == "t" * TEXT_MAX
    assert f.notes_value == "n" * NOTES_MAX


def test_rejected_save_escapes_input(client):
    tid = add(client, "original")
    r = save(client, tid, "", "</textarea><script>alert(1)</script>")
    assert r.status_code == 422
    assert "<script>" not in r.text
    assert parse(r.text).notes_value == "</textarea><script>alert(1)</script>"


def test_rejected_then_good_save_works(client):
    tid = add(client, "original")
    save(client, tid, "")
    assert_redirect(save(client, tid, "fixed"))
    assert state() == [(tid, "fixed", "", False)]


# ---------- task that doesn't exist ----------

def assert_404(r):
    assert r.status_code == 404
    assert 'role="alert"' in r.text
    assert "doesn&#39;t exist" in r.text


def test_edit_page_for_missing_task_is_404(client):
    tid = add(client, "real one")
    assert_404(client.get(f"/tasks/{tid + 999}/edit"))
    assert_404(client.get(f"/tasks/{ID_MAX}/edit"))


def test_edit_page_on_empty_db_is_404(client):
    assert_404(client.get("/tasks/1/edit"))


def test_save_missing_task_is_404_and_creates_nothing(client):
    tid = add(client, "real one")
    before = state()
    assert_404(save(client, tid + 999, "new"))
    assert_404(save(client, ID_MAX, "new"))
    assert state() == before


def test_save_deleted_task_is_404(client):
    tid = add(client, "will be deleted")
    keep = add(client, "other")
    client.post(f"/tasks/{tid}/delete", follow_redirects=False)
    r = save(client, tid, "too late")
    assert_404(r)
    assert "other" in r.text
    assert state() == [(keep, "other", "", False)]


def test_save_missing_task_with_bad_input_is_404(client):
    """A missing task is reported as missing, not as a form error on a page for a task that isn't there."""
    assert_404(save(client, 5, ""))
    assert db.list_tasks(ZEKE) == []


# ---------- bad ids ----------

BAD_IDS = [
    "0", "-1", "-9223372036854775808", "abc", "1.5", "1e3", "0x1", "one",
    str(2**63), str(2**64), "9" * 400,
    "1%20OR%201=1", "1;DROP TABLE tasks", "1'%20OR%20'1'='1", "1);DELETE FROM tasks;--", "%27",
    "*", "%2A", "..", "%2e%2e", "..%2F..%2Fetc%2Fpasswd", "%2F", "1%2F2",
    "null", "true", "[1]", "%00", "1%00", "1,2",
]


@pytest.mark.parametrize("bad", BAD_IDS)
def test_bad_ids_edit_nothing(client, bad):
    a = add(client, "first", "n1")
    b = add(client, "second", "n2")
    client.post(f"/tasks/{b}/done", follow_redirects=False)
    before = state()
    r = client.get(f"/tasks/{bad}/edit", follow_redirects=False)
    assert r.status_code in (404, 422), (bad, r.status_code)
    r = client.post(f"/tasks/{bad}/edit", data={"text": "hacked", "notes": "hacked"}, follow_redirects=False)
    assert r.status_code in (404, 422), (bad, r.status_code)
    assert state() == before == [(a, "first", "n1", False), (b, "second", "n2", True)]


@pytest.mark.parametrize("bad", ["0", "-1", str(2**63), str(10**30), "abc", "1.5"])
def test_out_of_range_and_non_int_are_422(client, bad):
    add(client, "only")
    before = state()
    assert client.get(f"/tasks/{bad}/edit").status_code == 422
    assert client.post(f"/tasks/{bad}/edit", data={"text": "x"}).status_code == 422
    assert state() == before


def test_empty_id_rejected(client):
    add(client, "only")
    before = state()
    assert client.get("/tasks//edit").status_code in (404, 422)
    assert client.post("/tasks//edit", data={"text": "x"}, follow_redirects=False).status_code in (404, 422)
    assert state() == before


@pytest.mark.parametrize("method", ["PUT", "DELETE", "PATCH"])
def test_other_methods_not_allowed(client, method):
    tid = add(client, "x")
    before = state()
    r = client.request(method, f"/tasks/{tid}/edit", follow_redirects=False)
    assert r.status_code == 405
    assert state() == before


# ---------- db layer directly ----------

def test_db_get_task():
    assert db.get_task(ZEKE, 1) is None
    db.add_task(ZEKE, "a", "n")
    assert db.get_task(ZEKE, 1) == {"id": 1, "text": "a", "notes": "n", "done": False}
    assert db.get_task(ZEKE, ID_MAX) is None


def test_db_update_task_changes_only_that_row():
    db.add_task(ZEKE, "a", "")
    db.add_task(ZEKE, "b", "")
    db.set_done(ZEKE, 1, True)
    assert db.update_task(ZEKE, 1, "A", "notes") is True
    assert db.get_task(ZEKE, 1) == {"id": 1, "text": "A", "notes": "notes", "done": True}
    assert db.get_task(ZEKE, 2) == {"id": 2, "text": "b", "notes": "", "done": False}


def test_db_update_task_returns_false_for_missing():
    assert db.update_task(ZEKE, 1, "x", "") is False
    assert db.update_task(ZEKE, ID_MAX, "x", "") is False
    assert db.list_tasks(ZEKE) == []
