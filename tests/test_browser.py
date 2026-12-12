"""Real-browser tests (SPEC.md section 6: "All features in section 1 work in a browser").

Each test starts the real app (uvicorn, in its own process) on a free local port,
pointed at a brand-new database file in pytest's temp folder, then drives it with
headless Chromium through the pytest-playwright plugin. The real taskforge.db is never touched.

Needs Chromium installed once: python -m playwright install chromium
"""
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest
from playwright.sync_api import Page, expect

ROOT = Path(__file__).resolve().parent.parent
REAL_DB = ROOT / "taskforge.db"  # the app's default database file (app/db.py)
STARTUP_TIMEOUT_S = 20


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(tmp_path):
    """Run the app in a separate process against a throwaway database; yield its base URL."""
    db_file = tmp_path / "browser.db"
    real_db_before = _file_fingerprint(REAL_DB)
    port = _free_port()
    env = {**os.environ, "DATABASE_PATH": str(db_file)}
    log_file = tmp_path / "server.log"
    with open(log_file, "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port)],
            cwd=ROOT,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + STARTUP_TIMEOUT_S
        while True:
            if proc.poll() is not None:
                pytest.fail(f"server exited early:\n{log_file.read_text(errors='replace')}")
            try:
                with urllib.request.urlopen(f"{url}/health", timeout=1) as r:
                    if r.status == 200:
                        break
            except OSError:
                pass
            if time.monotonic() > deadline:
                pytest.fail(f"server did not start in {STARTUP_TIMEOUT_S}s:\n{log_file.read_text(errors='replace')}")
            time.sleep(0.1)
        # Startup created the throwaway database.
        assert db_file.exists()
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
    # The real database was not created or changed.
    assert _file_fingerprint(REAL_DB) == real_db_before


def _file_fingerprint(path: Path):
    """(size, modified time) of a file, or None if it doesn't exist."""
    return (path.stat().st_size, path.stat().st_mtime_ns) if path.exists() else None


def submit_and_wait(page: Page, button) -> None:
    """Click a form button and wait until the browser has loaded the page the server sent back,
    so the next step can't act on the old page."""
    page.evaluate("window.__beforeSubmit = true")
    button.click()
    page.wait_for_function("() => window.__beforeSubmit === undefined")


def add_task(page: Page, text: str, notes: str = "") -> None:
    page.get_by_label("Task", exact=True).fill(text)
    if notes:
        page.get_by_label("Notes (optional)").fill(notes)
    submit_and_wait(page, page.get_by_role("button", name="Add task"))


def test_add_task(page: Page, live_server):
    page.goto(f"{live_server}/")
    expect(page.get_by_text("No tasks yet.")).to_be_visible()

    add_task(page, "Buy milk", "2 litres")

    open_list = page.locator("#tasks")
    expect(open_list.locator("li")).to_have_count(1)
    expect(open_list).to_contain_text("Buy milk")
    expect(open_list).to_contain_text("2 litres")
    expect(page.get_by_text("No completed tasks.")).to_be_visible()
    # Redirected back to the main page, so a refresh won't re-submit the form.
    expect(page).to_have_url(f"{live_server}/")
    page.reload()
    expect(open_list.locator("li")).to_have_count(1)


def test_add_task_blank_is_rejected(page: Page, live_server):
    """Bad input: spaces only passes the browser's 'required' check but the server must refuse it."""
    page.goto(f"{live_server}/")
    add_task(page, "   ")
    expect(page.get_by_role("alert")).to_contain_text("Task text is required")
    expect(page.locator("#tasks")).to_have_count(0)
    expect(page.get_by_text("No tasks yet.")).to_be_visible()


def test_task_text_shown_as_plain_text(page: Page, live_server):
    """XSS guard, end to end: HTML in a task must show as text, never run or become elements."""
    dialogs = []
    page.on("dialog", lambda d: (dialogs.append(d.message), d.dismiss()))
    page.goto(f"{live_server}/")
    add_task(page, "<script>alert(1)</script>", '<img src=x onerror="alert(2)">')

    item = page.locator("#tasks li")
    expect(item.locator("strong")).to_have_text("<script>alert(1)</script>")
    expect(item).to_contain_text('<img src=x onerror="alert(2)">')
    expect(page.locator("script")).to_have_count(0)
    expect(page.locator("img")).to_have_count(0)
    assert dialogs == []


def test_mark_done(page: Page, live_server):
    page.goto(f"{live_server}/")
    add_task(page, "Walk dog")
    add_task(page, "Water plants")

    submit_and_wait(page, page.locator("#tasks li", has_text="Walk dog").get_by_role("button", name="Mark done"))
    page.reload()  # the change was saved, not just shown

    completed = page.locator("#completed")
    expect(completed.locator("li")).to_have_count(1)
    expect(completed.locator("s")).to_have_text("Walk dog")  # shown crossed out
    open_list = page.locator("#tasks")
    expect(open_list.locator("li")).to_have_count(1)
    expect(open_list).to_contain_text("Water plants")
    expect(open_list).not_to_contain_text("Walk dog")


def test_mark_not_done(page: Page, live_server):
    page.goto(f"{live_server}/")
    add_task(page, "Pay rent")
    submit_and_wait(page, page.locator("#tasks li", has_text="Pay rent").get_by_role("button", name="Mark done"))
    expect(page.get_by_text("All tasks are done.")).to_be_visible()

    submit_and_wait(page, page.locator("#completed li", has_text="Pay rent").get_by_role("button", name="Mark not done"))
    page.reload()  # the change was saved, not just shown

    expect(page.locator("#tasks li")).to_have_count(1)
    expect(page.locator("#tasks")).to_contain_text("Pay rent")
    expect(page.locator("#completed")).to_have_count(0)
    expect(page.get_by_text("No completed tasks.")).to_be_visible()


def _answer_popup(page: Page, accept: bool) -> list:
    """Answer the next 'Are you sure?' popup with OK (accept) or Cancel; return the messages seen."""
    seen = []

    def handle(dialog):
        seen.append((dialog.type, dialog.message))
        dialog.accept() if accept else dialog.dismiss()

    page.once("dialog", handle)
    return seen


@pytest.mark.parametrize("where", ["open", "completed"])
def test_delete_ok_removes_task(page: Page, live_server, where):
    page.goto(f"{live_server}/")
    add_task(page, "Delete me", "old notes")
    add_task(page, "Keep me")
    list_id = "#tasks"
    if where == "completed":
        submit_and_wait(page, page.locator("#tasks li", has_text="Delete me").get_by_role("button", name="Mark done"))
        list_id = "#completed"

    seen = _answer_popup(page, accept=True)
    submit_and_wait(page, page.locator(f"{list_id} li", has_text="Delete me").get_by_role("button", name="Delete"))
    assert seen == [("confirm", "Are you sure?")]

    page.reload()  # gone from the database, not just from the screen
    expect(page.get_by_text("Delete me")).to_have_count(0)
    expect(page.get_by_text("old notes")).to_have_count(0)
    expect(page.locator("#tasks li")).to_have_count(1)
    expect(page.locator("#tasks")).to_contain_text("Keep me")
    expect(page.locator("#completed")).to_have_count(0)
    expect(page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("where", ["open", "completed"])
def test_delete_cancel_keeps_task(page: Page, live_server, where):
    page.goto(f"{live_server}/")
    add_task(page, "Not deleted", "still here")
    list_id = "#tasks"
    if where == "completed":
        submit_and_wait(page, page.locator("#tasks li", has_text="Not deleted").get_by_role("button", name="Mark done"))
        list_id = "#completed"

    requests = []
    page.on("request", lambda r: requests.append((r.method, r.url)))
    seen = _answer_popup(page, accept=False)
    page.locator(f"{list_id} li", has_text="Not deleted").get_by_role("button", name="Delete").click()
    assert seen == [("confirm", "Are you sure?")]
    page.wait_for_timeout(500)  # give a (wrong) form submission time to start
    assert requests == []  # Cancel sent nothing to the server

    page.reload()
    item = page.locator(f"{list_id} li")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("Not deleted")
    expect(item).to_contain_text("still here")


def _open_edit_page(page: Page, where: str, text: str) -> None:
    """From the main page, click Edit on the task in the open or completed list."""
    list_id = "#tasks"
    if where == "completed":
        submit_and_wait(page, page.locator("#tasks li", has_text=text).get_by_role("button", name="Mark done"))
        list_id = "#completed"
    submit_and_wait(page, page.locator(f"{list_id} li", has_text=text).get_by_role("button", name="Edit"))
    expect(page.get_by_role("heading", name="Edit task")).to_be_visible()


@pytest.mark.parametrize("where", ["open", "completed"])
def test_edit_save_updates_task(page: Page, live_server, where):
    page.goto(f"{live_server}/")
    add_task(page, "Buy milk", "2 litres")
    add_task(page, "Other task", "other notes")

    _open_edit_page(page, where, "Buy milk")
    # The edit page opens with the task's current text and notes filled in.
    expect(page.get_by_label("Task", exact=True)).to_have_value("Buy milk")
    expect(page.get_by_label("Notes (optional)")).to_have_value("2 litres")

    page.get_by_label("Task", exact=True).fill("Buy oat milk")
    page.get_by_label("Notes (optional)").fill("1 carton")
    submit_and_wait(page, page.get_by_role("button", name="Save"))

    expect(page).to_have_url(f"{live_server}/")
    page.reload()  # the change was saved, not just shown
    list_id = "#completed" if where == "completed" else "#tasks"
    item = page.locator(f"{list_id} li", has_text="Buy oat milk")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("1 carton")
    expect(page.get_by_text("Buy milk", exact=True)).to_have_count(0)
    expect(page.get_by_text("2 litres")).to_have_count(0)
    expect(page.locator("#tasks")).to_contain_text("Other task")
    expect(page.get_by_role("alert")).to_have_count(0)


@pytest.mark.parametrize("where", ["open", "completed"])
def test_edit_cancel_changes_nothing(page: Page, live_server, where):
    page.goto(f"{live_server}/")
    add_task(page, "Walk dog", "after lunch")

    _open_edit_page(page, where, "Walk dog")
    page.get_by_label("Task", exact=True).fill("Typed but not saved")
    page.get_by_label("Notes (optional)").fill("also not saved")

    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    page.get_by_role("link", name="Cancel").click()
    expect(page).to_have_url(f"{live_server}/")
    assert posts == []  # Cancel sent nothing to save

    page.reload()
    list_id = "#completed" if where == "completed" else "#tasks"
    item = page.locator(f"{list_id} li")
    expect(item).to_have_count(1)
    expect(item).to_contain_text("Walk dog")
    expect(item).to_contain_text("after lunch")
    expect(page.get_by_text("Typed but not saved")).to_have_count(0)


def test_edit_save_blank_is_rejected(page: Page, live_server):
    """Bad input: spaces only passes the browser's 'required' check but the server must refuse it."""
    page.goto(f"{live_server}/")
    add_task(page, "Keep this name")
    _open_edit_page(page, "open", "Keep this name")
    page.get_by_label("Task", exact=True).fill("   ")
    submit_and_wait(page, page.get_by_role("button", name="Save"))
    expect(page.get_by_role("alert")).to_contain_text("Task text is required")
    expect(page.get_by_role("heading", name="Edit task")).to_be_visible()

    page.goto(f"{live_server}/")
    expect(page.locator("#tasks li")).to_contain_text("Keep this name")
