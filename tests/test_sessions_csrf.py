"""Sessions, timeouts, logout, cookie flags and CSRF (SPEC.md 7.2 req 14-17): AT14-AT17, AT19.

The app checks every time against the database clock, so the tests age a session by moving its
stored times back (as the migration user, the table owner), never by waiting.
"""
from __future__ import annotations

import hashlib

import pytest

from app import auth
from tests import ad_helpers as h
from tests.fake_directory import TESTUSER2, ZEKE, ZEKE_PASSWORD
from tests.helpers import AuthedClient, csrf_from


def shift(postgres, column: str, interval: str, where: str = "true") -> None:
    """Move a sessions time column back by interval (e.g. '31 minutes')."""
    assert column in {"created_at", "last_seen"}
    with postgres.connect("migration") as conn:
        conn.execute(f"UPDATE sessions SET {column} = {column} - %s::interval WHERE {where}", (interval,))


def sessions(postgres) -> int:
    return h.count(postgres, "SELECT count(*) FROM sessions")


def goes_to_login(c, path="/") -> bool:
    r = c.get(path, follow_redirects=False)
    return r.status_code == 303 and r.headers["location"] == "/login"


@pytest.fixture
def zeke():
    return AuthedClient(h.main.app)


# ---------------- AT14: timeouts ----------------

def test_at14_idle_29_minutes_still_logged_in(postgres, zeke):
    shift(postgres, "last_seen", "29 minutes")
    assert zeke.get("/", follow_redirects=False).status_code == 200


def test_at14_idle_30_minutes_goes_to_login_and_session_is_removed(postgres, zeke):
    shift(postgres, "last_seen", "30 minutes 1 second", "owner IS NOT NULL")
    assert goes_to_login(zeke)
    assert h.logged_in_sessions(postgres) == 0


def test_at14_activity_refreshes_the_idle_timer(postgres, zeke):
    shift(postgres, "last_seen", "20 minutes")
    assert zeke.get("/").status_code == 200  # refreshes last_seen
    shift(postgres, "last_seen", "20 minutes")  # 40 minutes after login, 20 idle
    assert zeke.get("/", follow_redirects=False).status_code == 200


def test_at14_eight_hours_after_login_goes_to_login_even_when_active(postgres, zeke):
    shift(postgres, "created_at", "7 hours 59 minutes")
    assert zeke.get("/", follow_redirects=False).status_code == 200  # still active, still in
    shift(postgres, "created_at", "1 minute 1 second")
    assert goes_to_login(zeke)
    assert h.logged_in_sessions(postgres) == 0


def test_at14_expired_session_cannot_post(postgres, zeke):
    shift(postgres, "last_seen", "31 minutes")
    r = zeke.post("/tasks", data={"text": "after timeout", "notes": ""}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert h.count(postgres, "SELECT count(*) FROM tasks") == 0


def test_at14_expired_session_cookie_is_cleared(postgres, zeke):
    shift(postgres, "last_seen", "31 minutes")
    r = zeke.get("/", follow_redirects=False)
    assert any(c.startswith("taskforge_session=") and ("Max-Age=0" in c or "expires=" in c.lower())
               for c in h.set_cookie_headers(r))


def test_at14_maintenance_removes_expired_sessions_nobody_uses(postgres):
    AuthedClient(h.main.app, username="zeke")
    AuthedClient(h.main.app, username="testuser2")
    shift(postgres, "last_seen", "31 minutes", "username = 'zeke'")
    shift(postgres, "created_at", "8 hours 1 minute", "username = 'testuser2'")
    h.client().get("/login")  # one fresh pre-login session, still valid
    auth.maintenance()
    with postgres.connect("migration") as conn:
        rows = conn.execute("SELECT owner FROM sessions").fetchall()
    assert rows == [(None,)]


def test_at14_old_pre_login_session_cannot_log_in(postgres, fake_directory):
    c = h.client()
    token = h.login_token(c)
    shift(postgres, "created_at", "31 minutes")
    r = h.try_login(c, "zeke", ZEKE_PASSWORD, token=token)
    assert r.status_code == 403
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0


# ---------------- AT15: logout ----------------

def test_at15_logout_deletes_the_server_session_and_replay_fails(postgres, zeke):
    cookie = h.session_cookie(zeke)
    r = zeke.post("/logout", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert h.logged_in_sessions(postgres) == 0
    replay = h.client()
    replay.cookies.set(auth.COOKIE_NAME, cookie)
    assert goes_to_login(replay)


def test_at15_logout_is_audited(postgres, zeke):
    zeke.post("/logout")
    assert h.audit(postgres)[-1] == ("logout", "zeke", True, None)


def test_at15_get_logout_does_not_log_out(postgres, zeke):
    zeke.get("/logout", follow_redirects=False)
    assert h.logged_in_sessions(postgres) == 1
    assert zeke.get("/", follow_redirects=False).status_code == 200


def test_at15_logout_of_one_user_leaves_the_other_logged_in(postgres):
    a = AuthedClient(h.main.app, username="zeke")
    b = AuthedClient(h.main.app, username="testuser2")
    a.post("/logout")
    assert b.get("/", follow_redirects=False).status_code == 200


def test_at15_after_logout_back_shows_no_tasks(postgres, zeke):
    zeke.post("/tasks", data={"text": "private-after-logout", "notes": ""})
    zeke.post("/logout")
    r = zeke.get("/", follow_redirects=False)
    assert "private-after-logout" not in r.text


def _logged_in_pages(c) -> dict:
    c.post("/tasks", data={"text": "a task", "notes": ""})
    task_id = h.count(c.postgres, "SELECT max(id) FROM tasks")
    return {
        "index": c.get("/"),
        "edit": c.get(f"/tasks/{task_id}/edit"),
        "not-found": c.get("/tasks/999999/edit"),
        "add-error": c.post("/tasks", data={"text": "", "notes": ""}),
        "edit-error": c.post(f"/tasks/{task_id}/edit", data={"text": "", "notes": ""}),
    }


@pytest.fixture
def pages(postgres, zeke):
    zeke.postgres = postgres
    return _logged_in_pages(zeke)


@pytest.mark.parametrize("name", ["index", "edit", "not-found", "add-error", "edit-error"])
def test_at15_every_logged_in_page_has_a_logout_button(pages, name):
    html = pages[name].text
    assert 'action="/logout"' in html
    assert ">Log out</button>" in html
    # The logout form carries this session's token.
    form = html[html.index('action="/logout"'):]
    assert csrf_from(form) == csrf_from(pages["index"].text)


@pytest.mark.parametrize("name", ["index", "edit", "not-found", "add-error", "edit-error"])
def test_at15_every_logged_in_page_is_no_store(pages, name):
    assert pages[name].headers["cache-control"] == "no-store"


def test_at15_login_page_and_redirects_are_no_store():
    c = h.client()
    assert c.get("/login").headers["cache-control"] == "no-store"
    assert h.client().get("/", follow_redirects=False).headers["cache-control"] == "no-store"


# ---------------- AT16: new ID and token at login; only a hash stored ----------------

def test_at16_session_id_and_csrf_token_change_at_login(postgres):
    c = h.client()
    token_before = h.login_token(c)
    cookie_before = h.session_cookie(c)
    h.try_login(c, "zeke", ZEKE_PASSWORD, token=token_before)
    cookie_after = h.session_cookie(c)
    token_after = csrf_from(c.get("/").text)
    assert cookie_after and cookie_after != cookie_before
    assert token_after != token_before


def test_at16_pre_login_cookie_does_not_work_after_login(postgres):
    c = h.client()
    token = h.login_token(c)
    old_cookie = h.session_cookie(c)
    h.try_login(c, "zeke", ZEKE_PASSWORD, token=token)
    attacker = h.client()
    attacker.cookies.set(auth.COOKIE_NAME, old_cookie)
    assert goes_to_login(attacker)


def test_at16_pre_login_csrf_token_is_refused_after_login(postgres):
    c = h.client()
    token = h.login_token(c)
    h.try_login(c, "zeke", ZEKE_PASSWORD, token=token)
    r = c.post("/tasks", data={"text": "with old token", "notes": "", "csrf_token": token}, follow_redirects=False)
    assert r.status_code == 403
    r = c.post("/tasks", data={"text": "with old token", "notes": ""}, headers={"X-CSRF-Token": token},
               follow_redirects=False)
    assert r.status_code == 403
    assert h.count(postgres, "SELECT count(*) FROM tasks") == 0


def test_at16_planted_cookie_value_is_not_kept_at_login(postgres):
    """Session fixation: a cookie value chosen by an attacker never becomes the logged-in session."""
    c = h.client()
    planted = "attacker-chosen-session-id-" + "a" * 30
    # Same domain the app's own cookie gets, so the app's Set-Cookie replaces it in the jar.
    c.cookies.set(auth.COOKIE_NAME, planted, domain="testserver.local")
    h.try_login(c, "zeke", ZEKE_PASSWORD)
    assert h.session_cookie(c) != planted
    attacker = h.client()
    attacker.cookies.set(auth.COOKIE_NAME, planted)
    assert goes_to_login(attacker)


def test_at16_sessions_table_holds_only_a_hash(postgres):
    c = AuthedClient(h.main.app)
    cookie = h.session_cookie(c)
    stored = h.table_text(postgres, "sessions")
    assert cookie not in stored
    with postgres.connect("migration") as conn:
        hashes = [bytes(r[0]) for r in conn.execute("SELECT id_hash FROM sessions WHERE owner IS NOT NULL")]
    assert hashes == [hashlib.sha256(cookie.encode()).digest()]


def test_at16_session_id_has_at_least_32_random_bytes():
    cookies = {h.session_cookie(AuthedClient(h.main.app)) for _ in range(3)}
    assert len(cookies) == 3
    # token_urlsafe(32) gives 43 characters of base64 (32 bytes).
    assert all(len(c) >= 43 for c in cookies)


def test_at16_logging_in_again_discards_the_earlier_session(postgres):
    c = AuthedClient(h.main.app)
    first = h.session_cookie(c)
    token = csrf_from(c.get("/").text)
    r = c.post("/login", data={"username": "zeke", "password": ZEKE_PASSWORD, "csrf_token": token},
               follow_redirects=False)
    assert r.status_code == 303
    assert h.session_cookie(c) != first
    old = h.client()
    old.cookies.set(auth.COOKIE_NAME, first)
    assert goes_to_login(old)
    assert h.logged_in_sessions(postgres) == 1


def test_at16_over_long_cookie_is_treated_as_no_session():
    c = h.client()
    c.cookies.set(auth.COOKIE_NAME, "x" * 5000)
    assert goes_to_login(c)


def test_at16_owner_comes_from_the_session_owner_column(postgres):
    AuthedClient(h.main.app, username="testuser2")
    with postgres.connect("migration") as conn:
        assert conn.execute("SELECT owner, username FROM sessions WHERE owner IS NOT NULL").fetchall() == [
            (TESTUSER2, "testuser2")
        ]


# ---------------- AT17: cookie flags ----------------

def _session_set_cookie(response) -> str:
    found = [c for c in h.set_cookie_headers(response) if c.startswith(auth.COOKIE_NAME + "=")]
    assert len(found) == 1, found
    return found[0]


def _flags(header: str) -> dict:
    parts = [p.strip() for p in header.split(";")][1:]
    return {p.split("=", 1)[0].lower(): (p.split("=", 1)[1] if "=" in p else True) for p in parts}


@pytest.mark.parametrize("which", ["pre-login", "logged-in"])
def test_at17_cookie_flags(which):
    c = h.client()
    if which == "pre-login":
        response = c.get("/login")
    else:
        response = h.try_login(c, "zeke", ZEKE_PASSWORD)
    flags = _flags(_session_set_cookie(response))
    assert flags.get("httponly") is True
    assert str(flags.get("samesite")).lower() == "lax"
    assert flags.get("path") == "/"
    assert "domain" not in flags
    assert "secure" not in flags  # plain HTTP in this phase (known limit 2)


# ---------------- AT19: CSRF on every POST ----------------

BAD_TOKENS = {
    "missing": None,
    "empty": "",
    "wrong": "not-the-token-" + "z" * 40,
    "too-long": "t" * 10_000,
    "html": "<script>alert(1)</script>",
    "sql": "' OR '1'='1",
}


@pytest.fixture
def state(postgres):
    """zeke logged in with an open and a done task; testuser2 logged in (for cross-session tokens)."""
    z = AuthedClient(h.main.app, username="zeke")
    other = AuthedClient(h.main.app, username="testuser2")
    z.post("/tasks", data={"text": "first", "notes": ""})
    z.post("/tasks", data={"text": "second", "notes": ""})
    with postgres.connect("migration") as conn:
        ids = [r[0] for r in conn.execute("SELECT id FROM tasks ORDER BY id")]
    z.zeke_token = z.headers.pop("X-CSRF-Token")
    z.other_token = other.headers["X-CSRF-Token"]
    z.ids = ids
    return z


def snapshot(postgres) -> tuple:
    return (h.table_text(postgres, "tasks"), h.logged_in_sessions(postgres))


def _routes(ids):
    a, b = ids
    return {
        "add": (f"/tasks", {"text": "csrf added", "notes": ""}),
        "edit": (f"/tasks/{a}/edit", {"text": "csrf changed", "notes": ""}),
        "done": (f"/tasks/{a}/done", {}),
        "not-done": (f"/tasks/{a}/not-done", {}),
        "delete": (f"/tasks/{a}/delete", {}),
        "logout": ("/logout", {}),
    }


ROUTES = ["add", "edit", "done", "not-done", "delete", "logout"]


@pytest.mark.parametrize("bad", list(BAD_TOKENS))
@pytest.mark.parametrize("route", ROUTES)
def test_at19_form_post_with_bad_token_is_refused_and_changes_nothing(postgres, state, route, bad):
    path, data = _routes(state.ids)[route]
    if BAD_TOKENS[bad] is not None:
        data = {**data, "csrf_token": BAD_TOKENS[bad]}
    before = snapshot(postgres)
    r = state.post(path, data=data, follow_redirects=False)
    assert r.status_code == 403
    assert snapshot(postgres) == before


@pytest.mark.parametrize("route", ROUTES)
def test_at19_token_from_another_session_is_refused(postgres, state, route):
    path, data = _routes(state.ids)[route]
    before = snapshot(postgres)
    r = state.post(path, data={**data, "csrf_token": state.other_token}, follow_redirects=False)
    assert r.status_code == 403
    r = state.post(path, data=data, headers={"X-CSRF-Token": state.other_token}, follow_redirects=False)
    assert r.status_code == 403
    assert snapshot(postgres) == before


@pytest.mark.parametrize("route", ROUTES)
def test_at19_right_token_works(postgres, state, route):
    """Control: the same requests with the right token are accepted."""
    path, data = _routes(state.ids)[route]
    r = state.post(path, data={**data, "csrf_token": state.zeke_token}, follow_redirects=False)
    assert r.status_code == 303


@pytest.mark.parametrize("bad", list(BAD_TOKENS))
def test_at19_reorder_with_bad_header_token_is_refused(postgres, state, bad):
    headers = {} if BAD_TOKENS[bad] is None else {"X-CSRF-Token": BAD_TOKENS[bad][:8000]}
    before = snapshot(postgres)
    r = state.post("/tasks/reorder", json={"ids": list(reversed(state.ids))}, headers=headers)
    assert r.status_code == 403
    assert snapshot(postgres) == before


def test_at19_reorder_ignores_a_token_outside_the_header(postgres, state):
    before = snapshot(postgres)
    r = state.post("/tasks/reorder", json={"ids": list(reversed(state.ids)), "csrf_token": state.zeke_token})
    assert r.status_code == 403
    assert snapshot(postgres) == before


def test_at19_reorder_with_right_header_token_works(postgres, state):
    r = state.post("/tasks/reorder", json={"ids": list(reversed(state.ids))},
                   headers={"X-CSRF-Token": state.zeke_token})
    assert r.status_code == 204


@pytest.mark.parametrize("bad", list(BAD_TOKENS))
def test_at19_login_with_bad_token_is_refused_without_directory_call(postgres, fake_directory, bad):
    c = h.client()
    h.login_token(c)
    data = {"username": "zeke", "password": ZEKE_PASSWORD}
    if BAD_TOKENS[bad] is not None:
        data["csrf_token"] = BAD_TOKENS[bad]
    r = c.post("/login", data=data, follow_redirects=False)
    assert r.status_code == 403
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0
    assert ZEKE_PASSWORD not in r.text


def test_at19_login_with_no_cookie_is_refused(postgres, fake_directory):
    token = h.login_token(h.client())  # a real token, but from another browser
    r = h.client().post("/login", data={"username": "zeke", "password": ZEKE_PASSWORD, "csrf_token": token},
                        follow_redirects=False)
    assert r.status_code == 403
    assert fake_directory.calls == []


def test_at19_login_with_token_from_another_pre_login_session_is_refused(postgres, fake_directory):
    other_token = h.login_token(h.client())
    c = h.client()
    h.login_token(c)
    r = h.try_login(c, "zeke", ZEKE_PASSWORD, token=other_token)
    assert r.status_code == 403
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0


def test_at19_login_token_in_header_only_is_refused(postgres, fake_directory):
    c = h.client()
    token = h.login_token(c)
    r = c.post("/login", data={"username": "zeke", "password": ZEKE_PASSWORD},
               headers={"X-CSRF-Token": token}, follow_redirects=False)
    assert r.status_code == 403
    assert fake_directory.calls == []


def test_csrf_ok_unit():
    s = auth.Session(id_hash=b"x" * 32, owner=ZEKE, username="zeke", csrf_token="right-token-" + "r" * 40)
    assert auth.csrf_ok(s, s.csrf_token)
    for bad in (None, "", "wrong", s.csrf_token + "x", s.csrf_token[:-1], "x" * 201):
        assert not auth.csrf_ok(s, bad)
    assert not auth.csrf_ok(None, s.csrf_token)
