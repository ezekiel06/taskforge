"""taskforge: a small task list. Features get built from SPEC.md through the pipeline."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, Path as PathParam, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, StrictInt, ValidationError

from app import db

BASE = Path(__file__).parent
TEXT_MAX = 200
NOTES_MAX = 2000
# Largest id Postgres's BIGINT can store; bigger numbers would crash the query instead of giving 404.
ID_MAX = 2**63 - 1
# Postgres text can't hold the NUL character (code 0), so text containing it is rejected up front.
NO_NUL = r"^[^\x00]*$"


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Exit at startup, with a clear message, if settings are missing or Postgres can't be reached.
    # Tables come from Alembic migrations, run as a separate step before each deploy.
    db.check_connection()
    yield
    db.dispose_engine()


app = FastAPI(title="taskforge", lifespan=lifespan)
templates = Jinja2Templates(directory=BASE / "templates")
# The page's small JavaScript files (app/static/reorder.js).
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


class TaskIn(BaseModel):
    """Task text and notes from the add or edit form. Text is required; notes are optional. Whitespace is trimmed."""

    text: str = Field(min_length=1, max_length=TEXT_MAX, pattern=NO_NUL)
    notes: str = Field(default="", max_length=NOTES_MAX, pattern=NO_NUL)

    model_config = {"str_strip_whitespace": True}


def render_index(
    request: Request,
    error: str = "",
    form: dict | None = None,
    status_code: int = 200,
    page_error: str = "",
):
    tasks = db.list_tasks()
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "open_tasks": [t for t in tasks if not t["done"]],
            "done_tasks": [t for t in tasks if t["done"]],
            "error": error,
            "page_error": page_error,
            "form": form or {"text": "", "notes": ""},
            "text_max": TEXT_MAX,
            "notes_max": NOTES_MAX,
        },
        status_code=status_code,
    )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/", response_class=HTMLResponse)
def index(request: Request):
    return render_index(request)


def validate_task(text: str, notes: str) -> tuple[TaskIn | None, str]:
    """Check task text and notes (used by both add and edit). Returns (task, "") or (None, error message)."""
    try:
        return TaskIn(text=text, notes=notes), ""
    except ValidationError as exc:
        bad_fields = {err["loc"][0] for err in exc.errors()}
        messages = []
        if any(err["type"] == "string_pattern_mismatch" for err in exc.errors()):
            # NO_NUL failed: Postgres can't store the NUL character, so it is refused.
            messages.append("Text can't contain the NUL character (code 0).")
            bad_fields -= {err["loc"][0] for err in exc.errors() if err["type"] == "string_pattern_mismatch"}
        if "text" in bad_fields:
            messages.append(f"Task text is required and must be 1-{TEXT_MAX} characters.")
        if "notes" in bad_fields:
            messages.append(f"Notes can be up to {NOTES_MAX} characters.")
        return None, " ".join(messages)


def form_to_reshow(text: str, notes: str) -> dict:
    """What a rejected form shows again: the user's input, cut to the length limits."""
    return {"text": text[:TEXT_MAX], "notes": notes[:NOTES_MAX]}


@app.post("/tasks", response_class=HTMLResponse)
def create_task(request: Request, text: str = Form(""), notes: str = Form("")):
    task, error = validate_task(text, notes)
    if task is None:
        return render_index(request, error=error, form=form_to_reshow(text, notes), status_code=422)
    db.add_task(task.text, task.notes)
    # 303 = "go look at the main page now", so a browser refresh won't re-submit the form.
    return RedirectResponse(url="/", status_code=303)


def _not_found(request: Request):
    """Re-render the main page with a 404 and a plain message."""
    return render_index(request, page_error="That task doesn't exist (it may have been deleted).", status_code=404)


def _set_done_or_404(request: Request, task_id: int, done: bool):
    """Set a task's done flag and redirect home, or re-render the page with a 404 if it doesn't exist."""
    if not db.set_done(task_id, done):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


@app.post("/tasks/{task_id}/done", response_class=HTMLResponse)
def mark_done(request: Request, task_id: int = PathParam(ge=1, le=ID_MAX)):
    return _set_done_or_404(request, task_id, True)


@app.post("/tasks/{task_id}/not-done", response_class=HTMLResponse)
def mark_not_done(request: Request, task_id: int = PathParam(ge=1, le=ID_MAX)):
    return _set_done_or_404(request, task_id, False)


@app.post("/tasks/{task_id}/delete", response_class=HTMLResponse)
def delete_task_route(request: Request, task_id: int = PathParam(ge=1, le=ID_MAX)):
    # The "Are you sure?" popup runs in the browser; by the time this runs, the user said OK.
    if not db.delete_task(task_id):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


def render_edit(request: Request, task_id: int, form: dict, error: str = "", status_code: int = 200):
    """Show the edit page for one task, with the form filled in and any error message."""
    return templates.TemplateResponse(
        request=request,
        name="edit.html",
        context={
            "task_id": task_id,
            "form": form,
            "error": error,
            "text_max": TEXT_MAX,
            "notes_max": NOTES_MAX,
        },
        status_code=status_code,
    )


@app.get("/tasks/{task_id}/edit", response_class=HTMLResponse)
def edit_task_page(request: Request, task_id: int = PathParam(ge=1, le=ID_MAX)):
    task = db.get_task(task_id)
    if task is None:
        return _not_found(request)
    return render_edit(request, task_id, form={"text": task["text"], "notes": task["notes"]})


@app.post("/tasks/{task_id}/edit", response_class=HTMLResponse)
def edit_task(
    request: Request,
    task_id: int = PathParam(ge=1, le=ID_MAX),
    text: str = Form(""),
    notes: str = Form(""),
):
    if db.get_task(task_id) is None:
        return _not_found(request)
    task, error = validate_task(text, notes)
    if task is None:
        return render_edit(request, task_id, form=form_to_reshow(text, notes), error=error, status_code=422)
    # The task could be deleted between the check above and this update: still a 404.
    if not db.update_task(task_id, task.text, task.notes):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


class ReorderIn(BaseModel):
    """The new top-to-bottom order of the open tasks, sent by the drag-and-drop script.

    Each id must be a whole number (not text like "3", not true/false) in the valid id range.
    """

    ids: list[Annotated[StrictInt, Field(ge=1, le=ID_MAX)]]


@app.post("/tasks/reorder")
def reorder_tasks(order: ReorderIn):
    # Must list exactly the open tasks: none missing, none extra, none twice, no completed ones.
    if not db.reorder_open_tasks(order.ids):
        return PlainTextResponse(
            "That order doesn't match the open tasks. Reload the page and try again.", status_code=422
        )
    return Response(status_code=204)  # saved; nothing to send back
