"""Test helpers for logging in (SPEC.md 7.2). Not a test file (no test_ prefix).

AuthedClient is FastAPI's TestClient, already logged in through the real login page (as "zeke"
unless told otherwise), with the session's CSRF token sent on every request in the
X-CSRF-Token header. Tests that check login, logout or CSRF themselves use a plain TestClient.
"""
from __future__ import annotations

import re

from fastapi.testclient import TestClient

from tests.fake_directory import PASSWORDS

CSRF_INPUT_RE = re.compile(r'name="csrf_token" value="([^"]+)"')
CSRF_META_RE = re.compile(r'<meta name="csrf-token" content="([^"]+)">')


def csrf_from(html: str) -> str:
    match = CSRF_INPUT_RE.search(html) or CSRF_META_RE.search(html)
    assert match, "no CSRF token on the page"
    return match.group(1)


def log_in(client: TestClient, username: str = "zeke", password: str | None = None):
    """Log in through the real login page. Returns the POST /login response (not followed)."""
    page = client.get("/login")
    token = csrf_from(page.text)
    return client.post(
        "/login",
        data={"username": username, "password": PASSWORDS.get(username, "") if password is None else password,
              "csrf_token": token},
        follow_redirects=False,
    )


class AuthedClient(TestClient):
    def __init__(self, app, username: str = "zeke", **kwargs):
        super().__init__(app, **kwargs)
        self.username = username
        self.log_in()

    def log_in(self) -> None:
        response = log_in(self, self.username)
        assert response.status_code == 303 and response.headers["location"] == "/", response.text
        self.headers["X-CSRF-Token"] = csrf_from(self.get("/").text)
