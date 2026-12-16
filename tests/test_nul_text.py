"""Text containing the NUL character (code 0) is refused with 422 (SPEC.md 7.1).

Postgres text columns can't store NUL, so the app rejects it up front, for both add and edit,
in the task text and in the notes, and saves nothing.
"""
import pytest
from tests.helpers import AuthedClient as TestClient

from app import db
from tests.fake_directory import ZEKE
from app.main import NOTES_MAX, TEXT_MAX, app

NUL_TEXTS = [
    "\x00",
    "a\x00b",
    "\x00leading",
    "trailing\x00",
    "  \x00  ",
    "a" * (TEXT_MAX - 1) + "\x00",
    "<script>\x00alert(1)</script>",
    "'); DROP TABLE tasks; --\x00",
]


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def add(client, text, notes=""):
    return client.post("/tasks", data={"text": text, "notes": notes}, follow_redirects=False)


def edit(client, task_id, text, notes=""):
    return client.post(f"/tasks/{task_id}/edit", data={"text": text, "notes": notes}, follow_redirects=False)


# ---------- normal case (control) ----------

def test_text_without_nul_is_saved(client):
    assert add(client, "fine", "also fine").status_code == 303
    assert [(t["text"], t["notes"]) for t in db.list_tasks(ZEKE)] == [("fine", "also fine")]


# ---------- add ----------

@pytest.mark.parametrize("text", NUL_TEXTS, ids=repr)
def test_add_with_nul_in_text_is_refused(client, text):
    r = add(client, text)
    assert r.status_code == 422
    assert 'role="alert"' in r.text
    assert db.list_tasks(ZEKE) == []


@pytest.mark.parametrize("notes", ["\x00", "note\x00", "n" * (NOTES_MAX - 1) + "\x00"], ids=repr)
def test_add_with_nul_in_notes_is_refused(client, notes):
    r = add(client, "good text", notes)
    assert r.status_code == 422
    assert db.list_tasks(ZEKE) == []


def test_add_nul_page_still_escapes_html(client):
    r = add(client, "<script>\x00alert(1)</script>")
    assert r.status_code == 422
    assert "<script>\x00alert(1)</script>" not in r.text
    assert "<script>alert(1)</script>" not in r.text


def test_add_still_works_after_nul_refusal(client):
    assert add(client, "bad\x00").status_code == 422
    assert add(client, "good").status_code == 303
    assert [t["text"] for t in db.list_tasks(ZEKE)] == ["good"]


# ---------- edit ----------

@pytest.fixture
def task_id(client):
    assert add(client, "original", "original notes").status_code == 303
    return db.list_tasks(ZEKE)[0]["id"]


@pytest.mark.parametrize("text", NUL_TEXTS, ids=repr)
def test_edit_with_nul_in_text_is_refused(client, task_id, text):
    r = edit(client, task_id, text, "new notes")
    assert r.status_code == 422
    assert db.get_task(ZEKE, task_id) == {"id": task_id, "text": "original", "notes": "original notes", "done": False}


@pytest.mark.parametrize("notes", ["\x00", "note\x00", "n" * (NOTES_MAX - 1) + "\x00"], ids=repr)
def test_edit_with_nul_in_notes_is_refused(client, task_id, notes):
    r = edit(client, task_id, "new text", notes)
    assert r.status_code == 422
    assert db.get_task(ZEKE, task_id)["text"] == "original"
    assert db.get_task(ZEKE, task_id)["notes"] == "original notes"


def test_edit_nul_on_missing_task_is_404(client):
    assert edit(client, 999, "a\x00b").status_code == 404
    assert db.list_tasks(ZEKE) == []
