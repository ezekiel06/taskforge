"""One-time copy of the k3s tasks from the v1 SQLite file into Postgres (SPEC.md 7.1, req 13).

This is the only code that still reads a SQLite file (requirement 1). It runs as three
one-off Kubernetes Jobs, in this order (k8s/jobs/, steps in k8s/README.md):

    python -m scripts.copy_tasks copy SQLITE_FILE         as the app user
    python -m scripts.copy_tasks move-id-counter          as the migration user
    python -m scripts.copy_tasks verify SQLITE_FILE       as the app user

copy             Copies every task (same id, text, notes, done state and order). Refuses to run
                 unless Postgres's tasks table is empty, and refuses (saving nothing) if any task
                 breaks the app's limits: text 1-200 characters, notes up to 2000. Before
                 saving, it reads the tasks back and compares them with the SQLite file; on any difference nothing is saved.
move-id-counter  Moves Postgres's ID counter past the highest task id, so new tasks still save.
                 The app user isn't allowed to change the counter, so this runs as the migration
                 user. Safe to run again.
verify           Checks the task counts match and every task matches, then adds a test task and
                 takes it back (so nothing is left behind) to prove adding a task works.

The SQLite file is opened read-only and is never changed. Database settings come from the
same environment variables as the app and Alembic (app/settings.py). Nothing printed includes
a password, a connection string or any task's text.
"""
import argparse
import sqlite3
import sys
from pathlib import Path

from sqlalchemy import Connection, create_engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool

from app import settings
from app.main import NOTES_MAX, TEXT_MAX

COLUMNS = "id, text, notes, done, position"
PREFIX = "copy_tasks"


class CopyError(Exception):
    """The copy or check can't go ahead. The message holds no password and no task text."""


# ---------- reading the SQLite file ----------

def read_sqlite_tasks(path: Path) -> list[tuple]:
    """Every task in the v1 SQLite file, as (id, text, notes, done, position), sorted by id.

    The file is opened read-only (it is never changed). Each value is checked to be what v1
    stored; anything else stops the copy rather than being guessed at."""
    if not path.is_file():
        raise CopyError(f"SQLite file not found: {path}")
    try:
        # mode=ro: read-only. as_uri() quotes the path, so no character in it can add URI options.
        conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    except sqlite3.Error as exc:
        raise CopyError(f"Could not open the SQLite file {path}: {exc}") from None
    try:
        rows = conn.execute(f"SELECT {COLUMNS} FROM tasks ORDER BY id").fetchall()
    except sqlite3.Error as exc:
        raise CopyError(f"Could not read tasks from the SQLite file {path}: {exc}") from None
    finally:
        conn.close()
    return [_checked(row) for row in rows]


def _checked(row: tuple) -> tuple:
    task_id, text_, notes, done, position = row
    if type(task_id) is not int or task_id < 1:
        raise CopyError("A task in the SQLite file has an id that is not a positive whole number.")
    if type(text_) is not str or type(notes) is not str:
        raise CopyError(f"Task {task_id}: text or notes is not text.")
    if "\x00" in text_ or "\x00" in notes:
        # Postgres text can't hold the NUL character (v2 rejects it in forms too).
        raise CopyError(f"Task {task_id}: text or notes contains the NUL character, which Postgres can't store.")
    # The app's own limits (app/main.py). Every row is checked before anything is written, so
    # one task over a limit means nothing is saved.
    if not 1 <= len(text_) <= TEXT_MAX:
        raise CopyError(f"Task {task_id}: text is {len(text_)} characters; the limit is 1 to {TEXT_MAX}.")
    if len(notes) > NOTES_MAX:
        raise CopyError(f"Task {task_id}: notes are {len(notes)} characters; the limit is {NOTES_MAX}.")
    if type(done) is not int or done not in (0, 1):
        raise CopyError(f"Task {task_id}: done is not 0 or 1.")
    if type(position) is not int:
        raise CopyError(f"Task {task_id}: position is not a whole number.")
    return (task_id, text_, notes, bool(done), position)


# ---------- Postgres ----------

def _connect(role: str) -> Connection:
    try:
        db_settings = settings.load(role)
        wait_s = settings.connect_wait_seconds()
    except settings.SettingsError as exc:
        raise CopyError(str(exc)) from None
    engine = create_engine(
        db_settings.url(), echo=False, hide_parameters=True, poolclass=NullPool,
        connect_args=settings.connect_args(wait_s),
    )
    try:
        conn = settings.connect_with_retry(engine.connect, db_settings, PREFIX, wait_s)
    except Exception as exc:  # noqa: BLE001 - driver, DNS or bad host name: all mean "can't connect"
        raise CopyError(settings.connection_failure(db_settings, exc)) from None
    if conn.execute(text("SELECT rolsuper FROM pg_roles WHERE rolname = current_user")).scalar():
        conn.close()
        raise CopyError("Refusing to run as a Postgres superuser; use the app or migration user.")
    # End the check's transaction, so each step below starts (and commits) its own.
    conn.commit()
    return conn


def _postgres_tasks(conn: Connection) -> list[tuple]:
    rows = conn.execute(text(f"SELECT {COLUMNS} FROM tasks ORDER BY id")).all()
    return [tuple(r) for r in rows]


def _compare(sqlite_tasks: list[tuple], postgres_tasks: list[tuple]) -> None:
    """Raise CopyError unless both lists hold exactly the same tasks. Names ids, never text."""
    if len(sqlite_tasks) != len(postgres_tasks):
        raise CopyError(f"Task counts differ: SQLite has {len(sqlite_tasks)}, Postgres has {len(postgres_tasks)}.")
    different = [s[0] for s, p in zip(sqlite_tasks, postgres_tasks) if s != p]
    if different:
        shown = ", ".join(str(i) for i in different[:20])
        raise CopyError(f"{len(different)} task(s) differ between SQLite and Postgres (ids: {shown}).")


def copy(sqlite_path: Path) -> str:
    tasks = read_sqlite_tasks(sqlite_path)
    with _connect("app") as conn, conn.begin():
        # Nobody else may add or change tasks while the copy runs.
        conn.execute(text("LOCK TABLE tasks IN SHARE ROW EXCLUSIVE MODE"))
        existing = conn.execute(text("SELECT count(*) FROM tasks")).scalar()
        if existing:
            raise CopyError(f"Postgres already has {existing} task(s); the copy only runs into an empty table.")
        if tasks:
            conn.execute(
                text(f"INSERT INTO tasks ({COLUMNS}) VALUES (:id, :text, :notes, :done, :position)"),
                [dict(zip(("id", "text", "notes", "done", "position"), t)) for t in tasks],
            )
        # Raising here rolls the whole copy back: nothing is saved unless every task matches.
        _compare(tasks, _postgres_tasks(conn))
    return f"copied {len(tasks)} task(s); every task matches the SQLite file. Next: move-id-counter."


def move_id_counter() -> str:
    with _connect("migration") as conn, conn.begin():
        highest = conn.execute(text("SELECT max(id) FROM tasks")).scalar()
        if highest is None:
            return "no tasks in Postgres; the ID counter needs no change."
        # The next new task gets highest + 1, which no task in the table uses. (Ids of tasks
        # deleted earlier, above that, may be given out again; nothing refers to old ids.)
        conn.execute(text("SELECT setval(pg_get_serial_sequence('tasks', 'id'), :highest)"), {"highest": highest})
    return f"ID counter moved: the next new task gets id {highest + 1}."


def verify(sqlite_path: Path) -> str:
    tasks = read_sqlite_tasks(sqlite_path)
    with _connect("app") as conn:
        with conn.begin():
            _compare(tasks, _postgres_tasks(conn))
        # Prove a new task can be added (the ID counter is past every copied id), then take it
        # back. The counter still moves on by one, so one id number is skipped; that is harmless.
        trans = conn.begin()
        try:
            new_id = conn.execute(
                text("INSERT INTO tasks (text, notes, position) VALUES ('copy check', '', 0) RETURNING id")
            ).scalar()
        except Exception as exc:  # noqa: BLE001 - report any refusal as a failed check
            trans.rollback()
            raise CopyError(f"Adding a test task failed: {type(exc).__name__}") from None
        trans.rollback()
    highest = max((t[0] for t in tasks), default=0)
    if new_id <= highest:
        raise CopyError(f"The ID counter is behind: a new task got id {new_id}, but copied ids go up to {highest}.")
    return f"verified: {len(tasks)} task(s) in both, every task matches, and adding a task works (test task removed)."


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=f"python -m scripts.{PREFIX}", description=__doc__.split("\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)
    steps.add_parser("copy", help="copy every task, as the app user").add_argument("sqlite_file", type=Path)
    steps.add_parser("move-id-counter", help="move the ID counter past the highest id, as the migration user")
    steps.add_parser("verify", help="check every task matches and adding works, as the app user").add_argument(
        "sqlite_file", type=Path
    )
    args = parser.parse_args(argv)
    try:
        if args.step == "copy":
            message = copy(args.sqlite_file)
        elif args.step == "move-id-counter":
            message = move_id_counter()
        else:
            message = verify(args.sqlite_file)
    except CopyError as exc:
        print(f"{PREFIX} {args.step}: FAILED: {exc}", file=sys.stderr)
        return 1
    except SQLAlchemyError as exc:
        # Postgres refused something; nothing was saved. Show its reason, not the statement.
        orig = getattr(exc, "orig", None)
        reason = getattr(getattr(orig, "diag", None), "message_primary", None) or type(orig or exc).__name__
        print(f"{PREFIX} {args.step}: FAILED, nothing was saved: {reason}", file=sys.stderr)
        return 1
    print(f"{PREFIX} {args.step}: {message}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
