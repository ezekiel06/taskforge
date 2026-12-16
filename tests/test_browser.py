"""Real-browser tests (SPEC.md section 6: "All features in section 1 work in a browser").

Each test starts the real app (uvicorn, in its own process) on a free local port,
pointed at the run's throwaway Postgres (tests/conftest.py) as the app user, then drives it
with headless Chromium through the pytest-playwright plugin.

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

from tests.conftest import clean_env
from tests.fake_directory import PASSWORDS

ROOT = Path(__file__).resolve().parent.parent
STARTUP_TIMEOUT_S = 20


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(tmp_path, postgres, page: Page):
    """Run the app (with the fake directory, tests/fake_server.py) in a separate process against
    the throwaway database, log the browser in as zeke through the real login page, and yield
    the base URL."""
    port = _free_port()
    # Only the app user's login: not the superuser or migration passwords this process may hold.
    env = clean_env() | postgres.env(app=True)
    log_file = tmp_path / "server.log"
    with open(log_file, "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "tests.fake_server:app", "--host", "127.0.0.1", "--port", str(port)],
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
        # Log in through the real login page (SPEC 7.2); every test then starts logged in.
        page.goto(f"{url}/login")
        page.fill("#username", "zeke")
        page.fill("#password", PASSWORDS["zeke"])
        page.click("button[type=submit]")
        expect(page.get_by_text("Logged in as")).to_be_visible()
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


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
    # The only script on the page is the drag-and-drop file, not anything from the task.
    expect(page.locator("script")).to_have_count(1)
    expect(page.locator('script[src="/static/reorder.js"]')).to_have_count(1)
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


# ---------- reorder by drag-and-drop ----------

def _drag(page: Page, text: str, onto: str, half: str) -> None:
    """Drag the open task `text` onto the top or bottom half of the open task `onto`, and wait
    for the server to answer the save."""
    target = page.locator("#tasks li", has_text=onto)
    box = target.bounding_box()
    y = 3 if half == "top" else box["height"] - 3
    with page.expect_response(lambda r: r.url.endswith("/tasks/reorder")) as saved:
        page.locator("#tasks li", has_text=text).drag_to(target, target_position={"x": 5, "y": y})
    assert saved.value.status == 204


def test_drag_to_reorder_survives_reload(page: Page, live_server):
    page.goto(f"{live_server}/")
    for text in ("First", "Second", "Third"):
        add_task(page, text)
    expect(page.locator("#tasks li strong")).to_have_text(["First", "Second", "Third"])

    _drag(page, "Third", onto="First", half="top")  # bottom task to the top
    expect(page.locator("#tasks li strong")).to_have_text(["Third", "First", "Second"])
    page.reload()  # saved in the database, not just moved on screen
    expect(page.locator("#tasks li strong")).to_have_text(["Third", "First", "Second"])

    _drag(page, "Third", onto="Second", half="bottom")  # top task to the bottom
    page.reload()
    expect(page.locator("#tasks li strong")).to_have_text(["First", "Second", "Third"])

    _drag(page, "First", onto="Second", half="bottom")  # swap the top two
    page.reload()
    expect(page.locator("#tasks li strong")).to_have_text(["Second", "First", "Third"])
    expect(page.get_by_role("alert")).to_have_count(0)


def test_reorder_with_completed_tasks(page: Page, live_server):
    """Completed tasks aren't part of the drag list and stay where they were."""
    page.goto(f"{live_server}/")
    for text in ("Open A", "Done X", "Open B", "Done Y"):
        add_task(page, text)
    for text in ("Done X", "Done Y"):
        submit_and_wait(page, page.locator("#tasks li", has_text=text).get_by_role("button", name="Mark done"))
    expect(page.locator("#completed li[draggable]")).to_have_count(0)

    _drag(page, "Open B", onto="Open A", half="top")
    page.reload()
    expect(page.locator("#tasks li strong")).to_have_text(["Open B", "Open A"])
    expect(page.locator("#completed li s")).to_have_text(["Done X", "Done Y"])


def test_drop_in_same_place_sends_nothing(page: Page, live_server):
    page.goto(f"{live_server}/")
    add_task(page, "Stay")
    add_task(page, "Put")
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)
    target = page.locator("#tasks li", has_text="Stay")
    page.locator("#tasks li", has_text="Stay").drag_to(target, target_position={"x": 5, "y": 3})
    page.wait_for_timeout(500)  # give a (wrong) save time to start
    assert posts == []
    expect(page.locator("#tasks li strong")).to_have_text(["Stay", "Put"])


def test_refused_order_reloads_saved_order(page: Page, live_server):
    """If the page is out of date (a task was deleted in another tab), the server refuses the
    order and the page reloads to show what is really saved."""
    page.goto(f"{live_server}/")
    for text in ("Apple", "Banana", "Cherry"):
        add_task(page, text)
    # Delete "Banana" behind this page's back, as another tab would (same session, with its
    # CSRF token, SPEC 7.2 req 17).
    token = page.locator('meta[name="csrf-token"]').get_attribute("content")
    deleted = page.request.post(
        f"{live_server}/tasks/{_task_id(page, 'Banana')}/delete", headers={"X-CSRF-Token": token}, max_redirects=0
    )
    assert deleted.status == 303

    with page.expect_response(lambda r: r.url.endswith("/tasks/reorder")) as refused:
        page.locator("#tasks li", has_text="Cherry").drag_to(
            page.locator("#tasks li", has_text="Apple"), target_position={"x": 5, "y": 3}
        )
    assert refused.value.status == 422
    expect(page.locator("#tasks li strong")).to_have_text(["Apple", "Cherry"])  # reloaded from the server


@pytest.mark.parametrize("drop_on", [None, "h1"], ids=["escape", "outside-list"])
def test_cancelled_drag_puts_task_back_and_sends_nothing(page: Page, live_server, drop_on):
    """Start dragging a task over another one, then cancel: the task goes back to where it was
    and no order is saved. Escape ends a drag with no drop at all; letting go outside the list
    drops it somewhere else (here the page heading). Playwright's mouse can't hold a drag
    half-way, so this sends the browser's own drag events, in the order a real drag makes them."""
    page.goto(f"{live_server}/")
    for text in ("First", "Second", "Third"):
        add_task(page, text)
    posts = []
    page.on("request", lambda r: posts.append(r.url) if r.method == "POST" else None)

    page.evaluate(
        """(dropOn) => {
            const third = [...document.querySelectorAll('#tasks li')].find(li => li.textContent.includes('Third'));
            const first = [...document.querySelectorAll('#tasks li')].find(li => li.textContent.includes('First'));
            const data = new DataTransfer();
            const fire = (el, type, y) => el.dispatchEvent(
                new DragEvent(type, {bubbles: true, cancelable: true, dataTransfer: data, clientY: y}));
            fire(third, 'dragstart', 0);
            fire(first, 'dragover', first.getBoundingClientRect().top + 2);  // top half of First
            window.__midDrag = [...document.querySelectorAll('#tasks li strong')].map(s => s.textContent);
            if (dropOn) fire(document.querySelector(dropOn), 'drop', 0);
            fire(third, 'dragend', 0);
        }""",
        drop_on,
    )
    # Mid-drag, the list showed the task in its new spot; after the cancel it is back.
    assert page.evaluate("window.__midDrag") == ["Third", "First", "Second"]
    expect(page.locator("#tasks li strong")).to_have_text(["First", "Second", "Third"])
    page.wait_for_timeout(500)  # give a (wrong) save time to start
    assert posts == []
    page.reload()
    expect(page.locator("#tasks li strong")).to_have_text(["First", "Second", "Third"])


def _task_id(page: Page, text: str) -> str:
    return page.locator("#tasks li", has_text=text).get_attribute("data-id")
