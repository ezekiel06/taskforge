"""Tests for the "add a task" feature (SPEC.md section 1: add a task, see all tasks, tasks are saved).

Every test starts with an empty tasks table in the throwaway Postgres (see tests/conftest.py).
"""
import html

import pytest
from tests.helpers import AuthedClient as TestClient

from app import db
from tests.fake_directory import ZEKE
from app.main import NOTES_MAX, TEXT_MAX, app


@pytest.fixture
def client():
    # `with` runs the app's startup (the database check) against the throwaway Postgres.
    with TestClient(app) as c:
        yield c


def post_task(client, text=None, notes=None, **kwargs):
    data = {}
    if text is not None:
        data["text"] = text
    if notes is not None:
        data["notes"] = notes
    return client.post("/tasks", data=data, follow_redirects=False, **kwargs)


def assert_rejected(resp):
    assert resp.status_code == 422
    assert db.list_tasks(ZEKE) == []


def assert_error_shown(resp):
    assert resp.status_code == 422
    assert 'role="alert"' in resp.text


# ---------- normal case ----------

def test_add_task_with_notes_redirects_and_shows(client):
    r = post_task(client, "Buy milk", "2 litres")
    assert r.status_code == 303
    assert r.headers["location"] == "/"
    page = client.get("/")
    assert page.status_code == 200
    assert "Buy milk" in page.text
    assert "2 litres" in page.text
    assert 'role="alert"' not in page.text
    tasks = db.list_tasks(ZEKE)
    assert len(tasks) == 1
    assert tasks[0]["text"] == "Buy milk"
    assert tasks[0]["notes"] == "2 litres"


def test_add_task_without_notes_field(client):
    r = post_task(client, "Walk dog")
    assert r.status_code == 303
    tasks = db.list_tasks(ZEKE)
    assert [(t["text"], t["notes"]) for t in tasks] == [("Walk dog", "")]
    page = client.get("/")
    assert "Walk dog" in page.text
    assert 'class="notes"' not in page.text


def test_add_task_with_empty_notes(client):
    r = post_task(client, "Walk dog", "")
    assert r.status_code == 303
    assert db.list_tasks(ZEKE)[0]["notes"] == ""


def test_follow_redirect_lands_on_index(client):
    r = client.post("/tasks", data={"text": "Followed"})
    assert r.status_code == 200
    assert "Followed" in r.text


def test_empty_list_message(client):
    assert "No tasks yet." in client.get("/").text


def test_multiple_tasks_shown_in_insertion_order(client):
    names = ["first task", "second task", "third task"]
    for n in names:
        assert post_task(client, n).status_code == 303
    page = client.get("/").text
    positions = [page.index(n) for n in names]
    assert positions == sorted(positions)
    assert [t["text"] for t in db.list_tasks(ZEKE)] == names
    assert "No tasks yet." not in page


def test_whitespace_is_trimmed(client):
    r = post_task(client, "   padded text \t\n", "  padded notes  ")
    assert r.status_code == 303
    t = db.list_tasks(ZEKE)[0]
    assert t["text"] == "padded text"
    assert t["notes"] == "padded notes"


def test_whitespace_only_notes_saved_as_empty(client):
    r = post_task(client, "task", "    ")
    assert r.status_code == 303
    assert db.list_tasks(ZEKE)[0]["notes"] == ""


# ---------- persistence ----------

def test_persistence_via_db_and_fresh_client():
    with TestClient(app) as c1:
        assert post_task(c1, "persist me", "and my notes").status_code == 303
    stored = db.list_tasks(ZEKE)
    assert [(t["text"], t["notes"]) for t in stored] == [("persist me", "and my notes")]
    # A brand-new client (fresh app startup) still sees the task.
    with TestClient(app) as c2:
        page = c2.get("/")
        assert "persist me" in page.text
        assert "and my notes" in page.text
    assert len(db.list_tasks(ZEKE)) == 1  # startup did not wipe or duplicate


def test_written_to_the_configured_database(postgres):
    with TestClient(app) as c:
        post_task(c, "on disk")
    with postgres.connect("migration") as conn:
        rows = conn.execute("SELECT text FROM tasks").fetchall()
    assert rows == [("on disk",)]


# ---------- empty / missing input ----------

def test_empty_text_rejected(client):
    r = post_task(client, "", "some notes")
    assert_error_shown(r)
    assert_rejected(r)


@pytest.mark.parametrize("ws", [" ", "     ", "\t", "\n\n", " \t\r\n "])
def test_whitespace_only_text_rejected(client, ws):
    r = post_task(client, ws, "notes")
    assert_error_shown(r)
    assert_rejected(r)


def test_missing_text_field_rejected(client):
    r = post_task(client, notes="only notes")
    assert_error_shown(r)
    assert_rejected(r)


def test_no_body_at_all_rejected(client):
    r = client.post("/tasks", follow_redirects=False)
    assert_rejected(r)


def test_rejected_form_keeps_user_input(client):
    r = post_task(client, "", "keep these notes")
    assert_error_shown(r)
    assert "keep these notes" in r.text


# ---------- length limits ----------

def test_text_exactly_max_ok(client):
    text = "a" * TEXT_MAX
    assert TEXT_MAX == 200
    r = post_task(client, text)
    assert r.status_code == 303
    assert db.list_tasks(ZEKE)[0]["text"] == text


def test_text_over_max_rejected(client):
    r = post_task(client, "a" * (TEXT_MAX + 1))
    assert_error_shown(r)
    assert_rejected(r)


def test_text_way_over_max_rejected(client):
    r = post_task(client, "a" * 100_000)
    assert_error_shown(r)
    assert_rejected(r)


def test_text_max_with_surrounding_whitespace_ok(client):
    # Trimming happens before the length check.
    r = post_task(client, "   " + "b" * TEXT_MAX + "   ")
    assert r.status_code == 303
    assert db.list_tasks(ZEKE)[0]["text"] == "b" * TEXT_MAX


def test_notes_exactly_max_ok(client):
    notes = "n" * NOTES_MAX
    assert NOTES_MAX == 2000
    r = post_task(client, "task", notes)
    assert r.status_code == 303
    assert db.list_tasks(ZEKE)[0]["notes"] == notes


def test_notes_over_max_rejected(client):
    r = post_task(client, "task", "n" * (NOTES_MAX + 1))
    assert_error_shown(r)
    assert_rejected(r)


def test_unicode_length_counted_in_characters(client):
    # 200 multi-byte characters is still 200 characters.
    text = "é" * TEXT_MAX
    assert post_task(client, text).status_code == 303
    assert post_task(client, "é" * (TEXT_MAX + 1)).status_code == 422
    assert [t["text"] for t in db.list_tasks(ZEKE)] == [text]


# ---------- wrong types ----------

def test_json_body_instead_of_form_rejected(client):
    r = client.post("/tasks", json={"text": "json task", "notes": "x"}, follow_redirects=False)
    assert_rejected(r)


def test_json_non_string_values_rejected(client):
    r = client.post("/tasks", json={"text": 123, "notes": ["a", "b"]}, follow_redirects=False)
    assert_rejected(r)


def test_file_upload_instead_of_text_rejected(client):
    r = client.post(
        "/tasks",
        files={"text": ("evil.txt", b"file content", "text/plain")},
        follow_redirects=False,
    )
    assert r.status_code == 422
    assert db.list_tasks(ZEKE) == []


def test_numeric_looking_text_stored_as_string(client):
    r = post_task(client, "12345", "0")
    assert r.status_code == 303
    t = db.list_tasks(ZEKE)[0]
    assert t["text"] == "12345" and isinstance(t["text"], str)
    assert t["notes"] == "0"


def test_repeated_text_field_does_not_crash(client):
    r = client.post(
        "/tasks",
        content="text=one&text=two",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        follow_redirects=False,
    )
    assert r.status_code in (303, 422)
    assert len(db.list_tasks(ZEKE)) <= 1


def test_get_on_tasks_not_allowed(client):
    r = client.get("/tasks?text=sneaky")
    assert r.status_code == 405
    assert db.list_tasks(ZEKE) == []


# ---------- HTML / script injection ----------

XSS_TEXT = "<script>alert('x')</script>"
XSS_NOTES = '<img src=x onerror="alert(1)"><b>bold</b>'


def test_html_in_text_and_notes_escaped_on_page(client):
    assert post_task(client, XSS_TEXT, XSS_NOTES).status_code == 303
    page = client.get("/").text
    assert "<script>" not in page
    assert "<img" not in page
    assert "<b>bold</b>" not in page
    assert "&lt;script&gt;" in page
    assert html.escape(XSS_TEXT, quote=True).replace("&#x27;", "&#39;") in page
    assert "&lt;img src=x onerror=" in page
    # Stored literally, escaping happens only at display time.
    t = db.list_tasks(ZEKE)[0]
    assert t["text"] == XSS_TEXT
    assert t["notes"] == XSS_NOTES


def test_attribute_breakout_escaped_on_422_rerender(client):
    # Text too long, so the form is re-rendered with the user's text in value="..."
    payload = '"><script>alert(1)</script>' + "a" * TEXT_MAX
    r = post_task(client, payload, "</textarea><script>alert(2)</script>")
    assert_error_shown(r)
    assert_rejected(r)
    assert "<script>" not in r.text
    assert "</textarea><script>" not in r.text
    assert '"><script>' not in r.text
    assert "&#34;&gt;&lt;script&gt;" in r.text
    assert "&lt;/textarea&gt;&lt;script&gt;" in r.text


def test_script_in_notes_escaped_on_422_rerender(client):
    r = post_task(client, "", XSS_TEXT)
    assert_error_shown(r)
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text


def test_existing_tasks_escaped_on_422_rerender(client):
    post_task(client, XSS_TEXT)
    r = post_task(client, "")
    assert r.status_code == 422
    assert "<script>" not in r.text
    assert "&lt;script&gt;" in r.text
    assert len(db.list_tasks(ZEKE)) == 1


# ---------- SQL injection ----------

SQLI = [
    "x'); DROP TABLE tasks;--",
    "' OR '1'='1",
    "\"; DELETE FROM tasks; --",
    "Robert'); DROP TABLE tasks; --",
]


@pytest.mark.parametrize("payload", SQLI)
def test_sql_injection_stored_literally(client, payload, postgres):
    assert post_task(client, "safe first").status_code == 303
    assert post_task(client, payload, payload).status_code == 303
    tasks = db.list_tasks(ZEKE)
    assert [t["text"] for t in tasks] == ["safe first", payload]
    assert tasks[1]["notes"] == payload
    with postgres.connect("migration") as conn:
        exists = conn.execute("SELECT to_regclass('tasks')").fetchone()[0]
    assert exists is not None
    assert client.get("/").status_code == 200


# ---------- unicode ----------

@pytest.mark.parametrize(
    "text",
    ["café crème brûlée", "日本語のタスク", "\U0001F680 launch \U0001F389", "مرحبا"],
)
def test_unicode_text_round_trips(client, text):
    assert post_task(client, text, text).status_code == 303
    t = db.list_tasks(ZEKE)[0]
    assert t["text"] == text and t["notes"] == text
    assert text in client.get("/").text


def test_null_byte_in_text_does_not_crash(client):
    # Postgres can't store the NUL character, so it is refused up front (more in test_nul_text.py).
    r = post_task(client, "a\x00b")
    assert r.status_code == 422
    assert db.list_tasks(ZEKE) == []


# ---------- rejected input saves nothing ----------

def test_rejected_after_valid_does_not_add(client):
    post_task(client, "good one")
    for bad in ["", "   ", "z" * (TEXT_MAX + 1)]:
        assert post_task(client, bad).status_code == 422
    assert post_task(client, "ok", "n" * (NOTES_MAX + 1)).status_code == 422
    assert [t["text"] for t in db.list_tasks(ZEKE)] == ["good one"]


# --- Added after review fixes: field-specific errors and capped echo-back ---

def test_notes_too_long_error_names_notes_only():
    from tests.helpers import AuthedClient as TestClient
    from app.main import app, NOTES_MAX
    r = TestClient(app).post("/tasks", data={"text": "ok", "notes": "n" * (NOTES_MAX + 1)})
    assert r.status_code == 422
    assert "Notes can be up to" in r.text
    assert "Task text is required" not in r.text


def test_rejected_huge_input_is_not_echoed_in_full():
    from tests.helpers import AuthedClient as TestClient
    from app.main import app, TEXT_MAX
    r = TestClient(app).post("/tasks", data={"text": "z" * 100_000})
    assert r.status_code == 422
    assert "z" * (TEXT_MAX + 1) not in r.text
