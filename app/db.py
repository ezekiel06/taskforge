"""SQLite storage for tasks. All queries use ? placeholders (no user text in SQL)."""
import os
import sqlite3
from contextlib import closing


def db_path() -> str:
    return os.environ.get("DATABASE_PATH", "taskforge.db")


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(db_path())
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    with closing(connect()) as conn, conn:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                text TEXT NOT NULL,
                notes TEXT NOT NULL DEFAULT '',
                done INTEGER NOT NULL DEFAULT 0,
                position INTEGER NOT NULL DEFAULT 0
            )"""
        )
        # Databases created before "mark done" or "reorder" existed lack those columns: add them once.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        for name in ("done", "position"):
            if name not in columns:
                _add_column(conn, f"{name} INTEGER NOT NULL DEFAULT 0")
        # Tasks from before "reorder" have position 0: put them in the order they were added.
        # New tasks always get a position of 1 or more, so this only ever touches old rows.
        conn.execute("UPDATE tasks SET position = id WHERE position = 0")


def _add_column(conn: sqlite3.Connection, column_sql: str) -> None:
    """Add a column to the tasks table. column_sql is a fixed string from init_db, never user text."""
    try:
        conn.execute(f"ALTER TABLE tasks ADD COLUMN {column_sql}")
    except sqlite3.OperationalError as exc:
        # Another process starting at the same moment may have added it first.
        if "duplicate column name" not in str(exc):
            raise


def add_task(text: str, notes: str) -> None:
    with closing(connect()) as conn, conn:
        # A new task goes to the bottom of the list.
        conn.execute(
            "INSERT INTO tasks (text, notes, position) VALUES (?, ?, (SELECT COALESCE(MAX(position), 0) + 1 FROM tasks))",
            (text, notes),
        )


def list_tasks() -> list[dict]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT id, text, notes, done FROM tasks ORDER BY position, id").fetchall()
    return [{**dict(r), "done": bool(r["done"])} for r in rows]


def set_done(task_id: int, done: bool) -> bool:
    """Mark a task done or not done. Returns False if no task has that id."""
    with closing(connect()) as conn, conn:
        cur = conn.execute("UPDATE tasks SET done = ? WHERE id = ?", (int(done), task_id))
    return cur.rowcount == 1


def delete_task(task_id: int) -> bool:
    """Delete a task for good. Returns False if no task has that id."""
    with closing(connect()) as conn, conn:
        cur = conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    return cur.rowcount == 1


def get_task(task_id: int) -> dict | None:
    """One task by id, or None if no task has that id."""
    with closing(connect()) as conn:
        row = conn.execute("SELECT id, text, notes, done FROM tasks WHERE id = ?", (task_id,)).fetchone()
    return {**dict(row), "done": bool(row["done"])} if row else None


def update_task(task_id: int, text: str, notes: str) -> bool:
    """Change a task's text and notes (done/not done is left alone). Returns False if no task has that id."""
    with closing(connect()) as conn, conn:
        cur = conn.execute("UPDATE tasks SET text = ?, notes = ? WHERE id = ?", (text, notes, task_id))
    return cur.rowcount == 1


def reorder_open_tasks(ids: list[int]) -> bool:
    """Save a new order for the open (not done) tasks: ids, top to bottom.

    ids must contain every open task exactly once and nothing else. Otherwise nothing changes
    and the result is False. The check and the save happen in one locked step, so a task
    added or deleted at the same moment can't slip in between them.
    """
    with closing(connect()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")  # lock the database for writing until this block ends
        rows = conn.execute("SELECT id, position FROM tasks WHERE done = 0").fetchall()
        open_ids = {r["id"] for r in rows}
        if len(ids) != len(open_ids) or set(ids) != open_ids:
            return False
        # Give the open tasks their own existing position numbers, re-dealt in the new order.
        # Completed tasks keep theirs untouched.
        slots = sorted(r["position"] for r in rows)
        conn.executemany("UPDATE tasks SET position = ? WHERE id = ?", zip(slots, ids))
    return True
