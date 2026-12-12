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
                done INTEGER NOT NULL DEFAULT 0
            )"""
        )
        # Databases created before "mark done" existed lack the column: add it once.
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(tasks)")}
        if "done" not in columns:
            try:
                conn.execute("ALTER TABLE tasks ADD COLUMN done INTEGER NOT NULL DEFAULT 0")
            except sqlite3.OperationalError as exc:
                # Another process starting at the same moment may have added it first.
                if "duplicate column name" not in str(exc):
                    raise


def add_task(text: str, notes: str) -> None:
    with closing(connect()) as conn, conn:
        conn.execute("INSERT INTO tasks (text, notes) VALUES (?, ?)", (text, notes))


def list_tasks() -> list[dict]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT id, text, notes, done FROM tasks ORDER BY id").fetchall()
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
