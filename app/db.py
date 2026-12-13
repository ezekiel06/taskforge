"""Postgres storage for tasks, through SQLAlchemy.

Queries are plain SQL with named :placeholders, so user text is never joined into SQL.
The tables are created and changed only by Alembic migrations (migrations/), never here.
The app connects as the app user, which can read and write rows but not change tables.
"""
import threading

from sqlalchemy import Engine, create_engine, text

from app import settings


class DatabaseStartupError(Exception):
    """The app can't start: settings missing or the database unreachable. No password inside."""


_engine: Engine | None = None
_engine_lock = threading.Lock()


def engine() -> Engine:
    """The shared connection pool, made on first use from the app user's settings."""
    global _engine
    with _engine_lock:
        if _engine is None:
            _engine = create_engine(
                settings.load("app").url(),
                echo=False,  # SPEC 7.1 req 9: SQLAlchemy's query logging stays off
                hide_parameters=True,  # error messages never repeat task text
                pool_pre_ping=True,  # replace a pooled connection that died (e.g. Postgres restarted)
            )
        return _engine


def dispose_engine() -> None:
    """Close every pooled connection (app shutdown). The next query makes a fresh pool."""
    global _engine
    with _engine_lock:
        if _engine is not None:
            _engine.dispose()
            _engine = None


def check_connection() -> None:
    """Run at startup: fail with a clear message if settings are missing or the database
    can't be reached. `from None` drops the driver's own exception from the traceback."""
    try:
        db_settings = settings.load("app")
    except settings.SettingsError as exc:
        raise DatabaseStartupError(str(exc)) from None
    try:
        with engine().connect() as conn:
            is_superuser = conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar()
    except Exception as exc:  # noqa: BLE001 - any failure here (driver, DNS, bad host name) means "can't start"
        message = settings.connection_failure(db_settings, exc)
        raise DatabaseStartupError(message) from None
    if is_superuser:
        # SPEC 7.1: the app never uses the all-powerful superuser login.
        raise DatabaseStartupError("Refusing to run as a Postgres superuser; set DB_APP_USER to the app user.")


def add_task(text_: str, notes: str) -> None:
    with engine().begin() as conn:
        # One add at a time (same lock as reorder), so two tasks added at the same moment
        # can't both get the same "bottom" position.
        conn.execute(text("LOCK TABLE tasks IN SHARE ROW EXCLUSIVE MODE"))
        # A new task goes to the bottom of the list.
        conn.execute(
            text(
                "INSERT INTO tasks (text, notes, position) "
                "VALUES (:text, :notes, (SELECT COALESCE(MAX(position), 0) + 1 FROM tasks))"
            ),
            {"text": text_, "notes": notes},
        )


def list_tasks() -> list[dict]:
    with engine().connect() as conn:
        rows = conn.execute(text("SELECT id, text, notes, done FROM tasks ORDER BY position, id"))
        return [dict(r._mapping) for r in rows]


def set_done(task_id: int, done: bool) -> bool:
    """Mark a task done or not done. Returns False if no task has that id."""
    with engine().begin() as conn:
        result = conn.execute(text("UPDATE tasks SET done = :done WHERE id = :id"), {"done": done, "id": task_id})
    return result.rowcount == 1


def delete_task(task_id: int) -> bool:
    """Delete a task for good. Returns False if no task has that id."""
    with engine().begin() as conn:
        result = conn.execute(text("DELETE FROM tasks WHERE id = :id"), {"id": task_id})
    return result.rowcount == 1


def get_task(task_id: int) -> dict | None:
    """One task by id, or None if no task has that id."""
    with engine().connect() as conn:
        row = conn.execute(text("SELECT id, text, notes, done FROM tasks WHERE id = :id"), {"id": task_id}).first()
    return dict(row._mapping) if row else None


def update_task(task_id: int, text_: str, notes: str) -> bool:
    """Change a task's text and notes (done/not done is left alone). Returns False if no task has that id."""
    with engine().begin() as conn:
        result = conn.execute(
            text("UPDATE tasks SET text = :text, notes = :notes WHERE id = :id"),
            {"text": text_, "notes": notes, "id": task_id},
        )
    return result.rowcount == 1


def reorder_open_tasks(ids: list[int]) -> bool:
    """Save a new order for the open (not done) tasks: ids, top to bottom.

    ids must contain every open task exactly once and nothing else. Otherwise nothing changes
    and the result is False. The check and the save happen in one locked step, so a task
    added, deleted or marked done at the same moment can't slip in between them.
    """
    with engine().begin() as conn:
        # Blocks other writes to tasks (reads still work) until this transaction ends.
        conn.execute(text("LOCK TABLE tasks IN SHARE ROW EXCLUSIVE MODE"))
        rows = conn.execute(text("SELECT id, position FROM tasks WHERE NOT done")).all()
        open_ids = {r.id for r in rows}
        if len(ids) != len(open_ids) or set(ids) != open_ids:
            return False
        if not ids:  # no open tasks: nothing to save (SQLAlchemy refuses an empty batch)
            return True
        # Give the open tasks their own existing position numbers, re-dealt in the new order.
        # Completed tasks keep theirs untouched.
        slots = sorted(r.position for r in rows)
        conn.execute(
            text("UPDATE tasks SET position = :position WHERE id = :id"),
            [{"position": p, "id": i} for p, i in zip(slots, ids)],
        )
    return True
