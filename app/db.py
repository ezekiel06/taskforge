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
                notes TEXT NOT NULL DEFAULT ''
            )"""
        )


def add_task(text: str, notes: str) -> None:
    with closing(connect()) as conn, conn:
        conn.execute("INSERT INTO tasks (text, notes) VALUES (?, ?)", (text, notes))


def list_tasks() -> list[dict]:
    with closing(connect()) as conn:
        rows = conn.execute("SELECT id, text, notes FROM tasks ORDER BY id").fetchall()
    return [dict(r) for r in rows]
