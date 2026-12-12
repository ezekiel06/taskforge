"""taskforge: a small task list. Features get built from SPEC.md through the pipeline."""
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Form, Path as PathParam, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, ValidationError

from app import db

BASE = Path(__file__).parent
TEXT_MAX = 200
NOTES_MAX = 2000
# Largest id SQLite can store; bigger numbers would crash the query instead of giving 404.
ID_MAX = 2**63 - 1


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    yield


app = FastAPI(title="taskforge", lifespan=lifespan)
templates = Jinja2Templates(directory=BASE / "templates")


class TaskIn(BaseModel):
    """A new task. Text is required; notes are optional. Whitespace is trimmed."""

    text: str = Field(min_length=1, max_length=TEXT_MAX)
    notes: str = Field(default="", max_length=NOTES_MAX)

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


@app.post("/tasks", response_class=HTMLResponse)
def create_task(request: Request, text: str = Form(""), notes: str = Form("")):
    try:
        task = TaskIn(text=text, notes=notes)
    except ValidationError as exc:
        bad_fields = {err["loc"][0] for err in exc.errors()}
        messages = []
        if "text" in bad_fields:
            messages.append(f"Task text is required and must be 1-{TEXT_MAX} characters.")
        if "notes" in bad_fields:
            messages.append(f"Notes can be up to {NOTES_MAX} characters.")
        error = " ".join(messages)
        return render_index(request, error=error, form={"text": text[:TEXT_MAX], "notes": notes[:NOTES_MAX]}, status_code=422)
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
