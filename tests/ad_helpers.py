"""Shared helpers for the AD login tests (SPEC.md 7.2). Not a test file (no test_ prefix).

Small wrappers around the real login page plus direct reads of the new tables, done as the
migration user (the table owner) so the tests see exactly what is stored.
"""
from __future__ import annotations

import re

import markupsafe
from fastapi.testclient import TestClient

from app import auth, main
from tests.helpers import csrf_from

# The messages exactly as the page shows them (Jinja autoescapes the apostrophe).
FAILED_HTML = str(markupsafe.escape(main.LOGIN_FAILED))
UNAVAILABLE_HTML = str(markupsafe.escape(main.LOGIN_UNAVAILABLE))
TOKEN_RE = re.compile(r'(name="csrf_token" value=")[^"]+(")')


def client() -> TestClient:
    return TestClient(main.app)


def login_token(c: TestClient) -> str:
    """Open the login page (making a pre-login session) and return its CSRF token."""
    page = c.get("/login")
    assert page.status_code == 200
    return csrf_from(page.text)


def try_login(c: TestClient, username: str, password: str, token: str | None = None, **kwargs):
    """POST the login form (with a fresh token unless one is given); the response is not followed."""
    if token is None:
        token = login_token(c)
    return c.post(
        "/login",
        data={"username": username, "password": password, "csrf_token": token},
        follow_redirects=False,
        **kwargs,
    )


def without_token(html: str) -> str:
    """The page with its random CSRF token blanked, so two refusal pages can be compared."""
    return TOKEN_RE.sub(r"\1X\2", html)


def session_cookie(c: TestClient) -> str | None:
    return c.cookies.get(auth.COOKIE_NAME)


def set_cookie_headers(response) -> list[str]:
    return [v for k, v in response.headers.multi_items() if k.lower() == "set-cookie"]


def audit(postgres) -> list[tuple]:
    """Every audit entry, oldest first: (event, username, success, reason)."""
    with postgres.connect("migration") as conn:
        return conn.execute(
            "SELECT event, username, success, reason FROM login_audit ORDER BY id"
        ).fetchall()


def table_text(postgres, table: str) -> str:
    """Every row of a table as text (each column rendered by Postgres), for 'never stored' checks."""
    assert table in {"login_audit", "sessions", "login_attempts", "tasks"}
    with postgres.connect("migration") as conn:
        rows = conn.execute(f"SELECT t::text FROM {table} t").fetchall()  # fixed table names only
    return "\n".join(r[0] for r in rows)


def count(postgres, sql: str, params: tuple = ()) -> int:
    with postgres.connect("migration") as conn:
        return conn.execute(sql, params).fetchone()[0]


def logged_in_sessions(postgres) -> int:
    return count(postgres, "SELECT count(*) FROM sessions WHERE owner IS NOT NULL")
