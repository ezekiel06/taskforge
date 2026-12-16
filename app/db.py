"""Postgres storage for tasks, through SQLAlchemy.

Queries are plain SQL with named :placeholders, so user text is never joined into SQL.
The tables are created and changed only by Alembic migrations (migrations/), never here.
The app connects as the app user, which can read and write rows but not change tables.
Every task belongs to one user (SPEC.md 7.2 req 11); every task query is limited to that owner.
"""
import threading
import uuid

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


# Every task query names the owner (the logged-in user's AD objectGUID, SPEC 7.2 req 11), so a
# user can only ever see or change their own tasks. Another user's task id behaves exactly like
# an id that does not exist.


def add_task(owner: uuid.UUID, text_: str, notes: str) -> None:
    with engine().begin() as conn:
        # One add at a time (same lock as reorder), so two tasks added at the same moment
        # can't both get the same "bottom" position.
        conn.execute(text("LOCK TABLE tasks IN SHARE ROW EXCLUSIVE MODE"))
        # A new task goes to the bottom of this user's list.
        conn.execute(
            text(
                "INSERT INTO tasks (owner, text, notes, position) "
                "VALUES (:owner, :text, :notes, "
                "(SELECT COALESCE(MAX(position), 0) + 1 FROM tasks WHERE owner = :owner))"
            ),
            {"owner": owner, "text": text_, "notes": notes},
        )


def list_tasks(owner: uuid.UUID) -> list[dict]:
    with engine().connect() as conn:
        rows = conn.execute(
            text("SELECT id, text, notes, done FROM tasks WHERE owner = :owner ORDER BY position, id"),
            {"owner": owner},
        )
        return [dict(r._mapping) for r in rows]


def set_done(owner: uuid.UUID, task_id: int, done: bool) -> bool:
    """Mark one of this user's tasks done or not done. False if they have no task with that id."""
    with engine().begin() as conn:
        result = conn.execute(
            text("UPDATE tasks SET done = :done WHERE id = :id AND owner = :owner"),
            {"done": done, "id": task_id, "owner": owner},
        )
    return result.rowcount == 1


def delete_task(owner: uuid.UUID, task_id: int) -> bool:
    """Delete one of this user's tasks for good. False if they have no task with that id."""
    with engine().begin() as conn:
        result = conn.execute(
            text("DELETE FROM tasks WHERE id = :id AND owner = :owner"), {"id": task_id, "owner": owner}
        )
    return result.rowcount == 1


def get_task(owner: uuid.UUID, task_id: int) -> dict | None:
    """One of this user's tasks by id, or None."""
    with engine().connect() as conn:
        row = conn.execute(
            text("SELECT id, text, notes, done FROM tasks WHERE id = :id AND owner = :owner"),
            {"id": task_id, "owner": owner},
        ).first()
    return dict(row._mapping) if row else None


def update_task(owner: uuid.UUID, task_id: int, text_: str, notes: str) -> bool:
    """Change one of this user's tasks' text and notes (done/not done is left alone).
    False if they have no task with that id."""
    with engine().begin() as conn:
        result = conn.execute(
            text("UPDATE tasks SET text = :text, notes = :notes WHERE id = :id AND owner = :owner"),
            {"text": text_, "notes": notes, "id": task_id, "owner": owner},
        )
    return result.rowcount == 1


def reorder_open_tasks(owner: uuid.UUID, ids: list[int]) -> bool:
    """Save a new order for this user's open (not done) tasks: ids, top to bottom.

    ids must contain every one of their open tasks exactly once and nothing else. Otherwise
    nothing changes and the result is False. Other users' tasks are never looked at or moved.
    The check and the save happen in one locked step, so a task added, deleted or marked done
    at the same moment can't slip in between them.
    """
    with engine().begin() as conn:
        # Blocks other writes to tasks (reads still work) until this transaction ends.
        conn.execute(text("LOCK TABLE tasks IN SHARE ROW EXCLUSIVE MODE"))
        rows = conn.execute(
            text("SELECT id, position FROM tasks WHERE NOT done AND owner = :owner"), {"owner": owner}
        ).all()
        open_ids = {r.id for r in rows}
        if len(ids) != len(open_ids) or set(ids) != open_ids:
            return False
        if not ids:  # no open tasks: nothing to save (SQLAlchemy refuses an empty batch)
            return True
        # Give the open tasks their own existing position numbers, re-dealt in the new order.
        # Completed tasks keep theirs untouched.
        slots = sorted(r.position for r in rows)
        conn.execute(
            text("UPDATE tasks SET position = :position WHERE id = :id AND owner = :owner"),
            [{"position": p, "id": i, "owner": owner} for p, i in zip(slots, ids)],
        )
    return True
