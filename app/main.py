"""taskforge: a small task list. Features get built from SPEC.md through the pipeline.

v2 phase 2 (SPEC.md 7.2): only members of the AD group taskforge-users can log in, and each
person sees and changes only their own tasks.
"""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import FastAPI, Form, Header, Path as PathParam, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, StrictInt, ValidationError

from app import auth, db, directory_settings
from app.directory import Directory
from app.settings import SettingsError

BASE = Path(__file__).parent
TEXT_MAX = 200
NOTES_MAX = 2000
# Largest id Postgres's BIGINT can store; bigger numbers would crash the query instead of giving 404.
ID_MAX = 2**63 - 1
# Postgres text can't hold the NUL character (code 0), so text containing it is rejected up front.
NO_NUL = r"^[^\x00]*$"

# Pages anyone may open without logging in (SPEC 7.2 req 1). /health shows no task or user data.
PUBLIC_PATHS = {"/login", "/health"}
STATIC_PREFIX = "/static/"
# JSON requests made by the page's script get a plain 401 instead of a redirect to the login page.
SCRIPT_PATHS = {"/tasks/reorder"}

LOGIN_FAILED = "Username or password is wrong, or you don't have access."
LOGIN_UNAVAILABLE = "The login service is unavailable right now. Please try again in a few minutes."
LOGIN_FORM_EXPIRED = "The login form expired. Please try again."
CSRF_REFUSED = "This form has expired or did not come from taskforge. Reload the page and try again."


class StartupError(Exception):
    """The app can't start: a setting is missing or wrong. Never contains a password."""


def make_directory(settings: directory_settings.DirectorySettings) -> Directory:
    """The AD login checker. Tests replace this with one that talks to a fake directory."""
    return Directory(settings)


@asynccontextmanager
async def lifespan(app: FastAPI):
    # Exit at startup, with a clear message, if settings are missing or Postgres can't be reached.
    # Tables come from Alembic migrations, run as a separate step before each deploy.
    db.check_connection()
    try:
        settings = directory_settings.load()
    except SettingsError as exc:
        raise StartupError(str(exc)) from None
    # Checks the settings only; nothing is sent to the domain controller at startup.
    app.state.directory = make_directory(settings)
    yield
    db.dispose_engine()


app = FastAPI(title="taskforge", lifespan=lifespan)
templates = Jinja2Templates(directory=BASE / "templates")
# The page's small JavaScript files (app/static/reorder.js).
app.mount("/static", StaticFiles(directory=BASE / "static"), name="static")


def get_directory(request: Request) -> Directory:
    directory = getattr(request.app.state, "directory", None)
    if directory is None:  # app used without its startup step (some tests)
        directory = make_directory(directory_settings.load())
        request.app.state.directory = directory
    return directory


def _is_public(path: str) -> bool:
    return path in PUBLIC_PATHS or path.startswith(STATIC_PREFIX)


@app.middleware("http")
async def session_gate(request: Request, call_next):
    """Every page and action needs a logged-in session, except PUBLIC_PATHS and static files
    (SPEC 7.2 req 1). Logged-in pages are never cached by the browser (req 16)."""
    path = request.url.path
    if path == "/health" or path.startswith(STATIC_PREFIX):
        return await call_next(request)
    if auth.maintenance_due():
        await run_in_threadpool(auth.run_maintenance_if_due)
    cookie = request.cookies.get(auth.COOKIE_NAME)
    session = await run_in_threadpool(auth.load_session, cookie) if cookie else None
    request.state.session = session
    if not _is_public(path) and (session is None or not session.logged_in):
        if path in SCRIPT_PATHS:
            response = PlainTextResponse("Please log in again.", status_code=401)
        else:
            response = RedirectResponse(url="/login", status_code=303)
        if cookie and session is None:
            response.delete_cookie(auth.COOKIE_NAME, path="/")
    else:
        response = await call_next(request)
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error(request: Request, exc: RequestValidationError):
    # FastAPI's default 422 body repeats what was sent. The login form must never echo a
    # password or a username back (SPEC 7.2 req 10), so it gets the normal login page instead.
    if request.url.path == "/login":
        return await run_in_threadpool(_login_page, request, LOGIN_FAILED, 400)
    return await request_validation_exception_handler(request, exc)


def _set_session_cookie(response: Response, session_id: str) -> None:
    # HttpOnly: page scripts can't read it. SameSite=Lax: not sent with forms posted from other
    # sites. Not Secure in this phase: the app is plain HTTP on this PC until TLS in phase 3.
    response.set_cookie(auth.COOKIE_NAME, session_id, httponly=True, samesite="lax", path="/", secure=False)


def _login_page(request: Request, error: str = "", status_code: int = 200) -> HTMLResponse:
    """The login page, with a CSRF token from a pre-login session (made here if needed)."""
    session = getattr(request.state, "session", None)
    new_cookie = None
    if session is None:
        new_cookie, session = auth.start_pre_login_session()
    response = templates.TemplateResponse(
        request=request,
        name="login.html",
        context={"error": error, "csrf_token": session.csrf_token, "password_max": auth.PASSWORD_MAX},
        status_code=status_code,
    )
    if new_cookie:
        _set_session_cookie(response, new_cookie)
    return response


@app.get("/login", response_class=HTMLResponse)
def login_page(request: Request):
    session = request.state.session
    if session is not None and session.logged_in:
        return RedirectResponse(url="/", status_code=303)
    return _login_page(request)


@app.post("/login", response_class=HTMLResponse)
def login_submit(
    request: Request,
    username: str = Form(""),
    password: str = Form(""),
    csrf_token: str = Form(""),
):
    session = request.state.session
    if not auth.csrf_ok(session, csrf_token):
        return _login_page(request, LOGIN_FORM_EXPIRED, 403)
    result = auth.login(get_directory(request), username, password)
    if result.user is None:
        if result.unavailable:
            return _login_page(request, LOGIN_UNAVAILABLE, 503)
        return _login_page(request, LOGIN_FAILED, 401)
    # New session ID and CSRF token; the pre-login ones stop working (req 14, 17).
    session_id = auth.start_session(result.user, session)
    # Always to the main page: a redirect target is never taken from the request (req 1).
    response = RedirectResponse(url="/", status_code=303)
    _set_session_cookie(response, session_id)
    return response


def _csrf_refused(request: Request, form_token: str = "", header_token: str | None = None) -> Response | None:
    """None if the request carries this session's CSRF token (form field or X-CSRF-Token
    header); otherwise a 403 that changes nothing (SPEC 7.2 req 17)."""
    session = request.state.session
    if auth.csrf_ok(session, form_token) or auth.csrf_ok(session, header_token):
        return None
    return PlainTextResponse(CSRF_REFUSED, status_code=403)


@app.post("/logout")
def logout(
    request: Request,
    csrf_token: str = Form(""),
    x_csrf_token: Annotated[str | None, Header()] = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    auth.end_session(request.state.session)
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response


class TaskIn(BaseModel):
    """Task text and notes from the add or edit form. Text is required; notes are optional. Whitespace is trimmed."""

    text: str = Field(min_length=1, max_length=TEXT_MAX, pattern=NO_NUL)
    notes: str = Field(default="", max_length=NOTES_MAX, pattern=NO_NUL)

    model_config = {"str_strip_whitespace": True}


def _owner(request: Request):
    """The logged-in user's AD objectGUID. Always from the session, never from the request."""
    return request.state.session.owner


def _page_context(request: Request) -> dict:
    session = request.state.session
    return {"username": session.username, "csrf_token": session.csrf_token}


def render_index(
    request: Request,
    error: str = "",
    form: dict | None = None,
    status_code: int = 200,
    page_error: str = "",
):
    tasks = db.list_tasks(_owner(request))
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            **_page_context(request),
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


CsrfHeader = Annotated[str | None, Header()]


@app.post("/tasks", response_class=HTMLResponse)
def create_task(
    request: Request,
    text: str = Form(""),
    notes: str = Form(""),
    csrf_token: str = Form(""),
    x_csrf_token: CsrfHeader = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    task, error = validate_task(text, notes)
    if task is None:
        return render_index(request, error=error, form=form_to_reshow(text, notes), status_code=422)
    db.add_task(_owner(request), task.text, task.notes)
    # 303 = "go look at the main page now", so a browser refresh won't re-submit the form.
    return RedirectResponse(url="/", status_code=303)


def _not_found(request: Request):
    """Re-render the main page with a 404 and a plain message. Another user's task looks
    exactly like one that doesn't exist (SPEC 7.2 req 11)."""
    return render_index(request, page_error="That task doesn't exist (it may have been deleted).", status_code=404)


def _set_done_or_404(request: Request, task_id: int, done: bool):
    """Set a task's done flag and redirect home, or re-render the page with a 404 if it doesn't exist."""
    if not db.set_done(_owner(request), task_id, done):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


@app.post("/tasks/{task_id}/done", response_class=HTMLResponse)
def mark_done(
    request: Request,
    task_id: int = PathParam(ge=1, le=ID_MAX),
    csrf_token: str = Form(""),
    x_csrf_token: CsrfHeader = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    return _set_done_or_404(request, task_id, True)


@app.post("/tasks/{task_id}/not-done", response_class=HTMLResponse)
def mark_not_done(
    request: Request,
    task_id: int = PathParam(ge=1, le=ID_MAX),
    csrf_token: str = Form(""),
    x_csrf_token: CsrfHeader = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    return _set_done_or_404(request, task_id, False)


@app.post("/tasks/{task_id}/delete", response_class=HTMLResponse)
def delete_task_route(
    request: Request,
    task_id: int = PathParam(ge=1, le=ID_MAX),
    csrf_token: str = Form(""),
    x_csrf_token: CsrfHeader = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    # The "Are you sure?" popup runs in the browser; by the time this runs, the user said OK.
    if not db.delete_task(_owner(request), task_id):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


def render_edit(request: Request, task_id: int, form: dict, error: str = "", status_code: int = 200):
    """Show the edit page for one task, with the form filled in and any error message."""
    return templates.TemplateResponse(
        request=request,
        name="edit.html",
        context={
            **_page_context(request),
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
    task = db.get_task(_owner(request), task_id)
    if task is None:
        return _not_found(request)
    return render_edit(request, task_id, form={"text": task["text"], "notes": task["notes"]})


@app.post("/tasks/{task_id}/edit", response_class=HTMLResponse)
def edit_task(
    request: Request,
    task_id: int = PathParam(ge=1, le=ID_MAX),
    text: str = Form(""),
    notes: str = Form(""),
    csrf_token: str = Form(""),
    x_csrf_token: CsrfHeader = None,
):
    if refused := _csrf_refused(request, csrf_token, x_csrf_token):
        return refused
    owner = _owner(request)
    if db.get_task(owner, task_id) is None:
        return _not_found(request)
    task, error = validate_task(text, notes)
    if task is None:
        return render_edit(request, task_id, form=form_to_reshow(text, notes), error=error, status_code=422)
    # The task could be deleted between the check above and this update: still a 404.
    if not db.update_task(owner, task_id, task.text, task.notes):
        return _not_found(request)
    return RedirectResponse(url="/", status_code=303)


class ReorderIn(BaseModel):
    """The new top-to-bottom order of the open tasks, sent by the drag-and-drop script.

    Each id must be a whole number (not text like "3", not true/false) in the valid id range.
    """

    ids: list[Annotated[StrictInt, Field(ge=1, le=ID_MAX)]]


@app.post("/tasks/reorder")
def reorder_tasks(request: Request, order: ReorderIn, x_csrf_token: CsrfHeader = None):
    # The drag-and-drop script sends the CSRF token in the X-CSRF-Token header.
    if refused := _csrf_refused(request, "", x_csrf_token):
        return refused
    # Must list exactly the user's open tasks: none missing, none extra, none twice, no completed ones.
    if not db.reorder_open_tasks(_owner(request), order.ids):
        return PlainTextResponse(
            "That order doesn't match the open tasks. Reload the page and try again.", status_code=422
        )
    return Response(status_code=204)  # saved; nothing to send back
