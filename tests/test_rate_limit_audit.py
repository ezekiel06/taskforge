"""Login rate limit, audit log and audit retention (SPEC.md 7.2 req 18-21): AT18, AT20, AT21.

The app uses the database clock, so failures are placed in time by writing login_attempts rows
(or moving them back) as the migration user, the table owner. No test waits for real minutes.
"""
from __future__ import annotations

import logging
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

import psycopg
import pytest

from app import auth, directory_settings
from app.directory import Directory
from tests import ad_helpers as h
from tests.conftest import ROOT, clean_env
from tests.fake_directory import OUTSIDER_PASSWORD, ZEKE_PASSWORD, FakeAccount
from tests.helpers import csrf_from
from tests.startup_helpers import free_port, running_app

T0 = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def failures(*minutes: float) -> list[datetime]:
    """Counted failures at these minutes, newest first (as auth.login reads them)."""
    return sorted((at(m) for m in minutes), reverse=True)


# ---------------- AT18: the rule itself (auth._blocked) ----------------

@pytest.mark.parametrize(
    "fails,now,blocked",
    [
        ([], 0, False),
        ([0], 1, False),
        ([0, 1], 2, False),
        ([0, 1, 2], 3, True),
        ([0, 1, 2], 30, True),       # not free at minute 30 ...
        ([0, 1, 2], 31.99, True),
        ([0, 1, 2], 32, False),      # ... but at minute 32: 30 minutes after the last failure
        ([0, 1, 2], 45, False),
        ([0, 29, 58], 59, True),     # each < 30 min after the one before: a chain of 3
        ([0, 29, 58], 87.99, True),
        ([0, 29, 58], 88, False),
        ([0, 30, 31], 32, False),    # 30 minutes between the first two breaks the chain
        ([0, 31, 32], 33, False),
        ([0, 1, 31, 32], 33, False),  # two pairs, never three in a chain
        ([0, 1, 2, 3, 4], 5, True),
        ([0, 1, 2, 40, 41], 42, False),  # old run is over; only 2 in the new one
        ([0, 1, 2, 40, 41, 42], 43, True),
    ],
)
def test_at18_blocked_rule(fails, now, blocked):
    assert auth._blocked(failures(*fails), at(now)) is blocked


def test_at18_blocked_rule_limit_values():
    assert auth.FAILURE_LIMIT == 3
    assert auth.FAILURE_WINDOW == timedelta(minutes=30)


# ---------------- AT18: through the real login ----------------

def key(username: str) -> bytes:
    return auth._username_key(username)


def add_failures(postgres, username: str, *minutes_ago: float, counts: bool = True) -> None:
    """Counted failed tries for username, this many minutes before the database's now()."""
    with postgres.connect("migration") as conn:
        for m in minutes_ago:
            conn.execute(
                "INSERT INTO login_attempts (username_hash, at, counts, outcome) "
                "VALUES (%s, now() - make_interval(secs => %s), %s, 'failure')",
                (key(username), m * 60, counts),
            )


def binds(fake) -> int:
    return len(fake.bind_calls())


def test_at18_fourth_try_refused_without_directory_call_even_with_right_password(postgres, fake_directory):
    for _ in range(3):
        assert h.try_login(h.client(), "zeke", "wrong-pw").status_code == 401
    assert binds(fake_directory) == 3
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert h.FAILED_HTML in r.text
    assert binds(fake_directory) == 3
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres)[-1] == ("login", "zeke", False, "rate limited")


def test_at18_another_username_is_unaffected(postgres, fake_directory):
    for _ in range(3):
        h.try_login(h.client(), "zeke", "wrong-pw")
    r = h.try_login(h.client(), "testuser2", "testuser2-test-password-2")
    assert r.status_code == 303


def test_at18_unknown_usernames_are_counted_too(fake_directory):
    for _ in range(3):
        h.try_login(h.client(), "ghost", "pw")
    before = binds(fake_directory)
    h.try_login(h.client(), "ghost", "pw")
    assert binds(fake_directory) == before


def test_at18_rate_limited_tries_do_not_extend_the_block(postgres, fake_directory):
    add_failures(postgres, "zeke", 31.5, 30.5, 29.5)  # last failure 29.5 minutes ago: blocked
    for _ in range(5):
        h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert binds(fake_directory) == 0
    with postgres.connect("migration") as conn:
        conn.execute("UPDATE login_attempts SET at = at - interval '1 minute'")
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_not_in_group_does_not_count(postgres, fake_directory):
    for _ in range(5):
        h.try_login(h.client(), "outsider", OUTSIDER_PASSWORD)
    assert binds(fake_directory) == 5
    assert [r[3] for r in h.audit(postgres)] == ["not in group"] * 5


def test_at18_refused_input_does_not_count(fake_directory):
    for bad in ("", "  ", "x" * 300):
        for _ in range(2):
            h.try_login(h.client(), "zeke", bad)
    assert binds(fake_directory) == 0
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_unreachable_at_connect_does_not_count(fake_directory):
    fake_directory.unreachable = True
    for _ in range(4):
        h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    fake_directory.unreachable = False
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_timeout_after_bind_sent_counts(fake_directory):
    fake_directory.bind_timeout = True
    for _ in range(3):
        assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 503
    fake_directory.bind_timeout = False
    before = binds(fake_directory)
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert binds(fake_directory) == before


def test_at18_success_does_not_reset_the_count(postgres, fake_directory):
    h.try_login(h.client(), "zeke", "wrong-1")
    h.try_login(h.client(), "zeke", "wrong-2")
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303
    h.try_login(h.client(), "zeke", "wrong-3")
    before = binds(fake_directory)
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 401
    assert binds(fake_directory) == before


@pytest.mark.parametrize(
    "fails_ago,blocked",
    [
        ((2.0, 1.0, 0.1), True),           # minutes 0, 1, 2; now is minute 2.1
        ((30.0, 29.0, 28.0), True),        # now is minute 30 of failures at 0/1/2: still refused
        ((31.9, 30.9, 29.9), True),        # minute 31.9
        ((32.0, 31.0, 30.0), False),       # minute 32: 30 minutes after the last failure
        ((33.0, 32.0, 31.0), False),
    ],
    ids=["minute-2", "minute-30", "minute-31.9", "minute-32", "minute-33"],
)
def test_at18_failures_at_minutes_0_1_2_block_until_minute_32(postgres, fake_directory, fails_ago, blocked):
    add_failures(postgres, "zeke", *fails_ago)
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    if blocked:
        assert r.status_code == 401 and binds(fake_directory) == 0
    else:
        assert r.status_code == 303 and binds(fake_directory) == 1


def test_at18_long_chain_each_under_30_minutes_still_blocks(postgres, fake_directory):
    add_failures(postgres, "zeke", 58.0, 29.5, 1.0)
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 401
    assert binds(fake_directory) == 0


def test_at18_gap_of_30_minutes_breaks_the_chain(postgres, fake_directory):
    add_failures(postgres, "zeke", 40.0, 9.0, 1.0)
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_non_counting_rows_are_ignored(postgres, fake_directory):
    add_failures(postgres, "zeke", 3.0, 2.0, 1.0, counts=False)
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_tries_work_again_after_the_wait_end_to_end(postgres, fake_directory):
    for _ in range(3):
        h.try_login(h.client(), "zeke", "wrong-pw")
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 401
    with postgres.connect("migration") as conn:
        conn.execute("UPDATE login_attempts SET at = at - interval '30 minutes 1 second'")
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_at18_rate_limit_key_is_a_hash_of_the_lower_cased_username(postgres):
    h.try_login(h.client(), "ZeKe", "wrong-pw")
    with postgres.connect("migration") as conn:
        stored = [bytes(r[0]) for r in conn.execute("SELECT username_hash FROM login_attempts")]
    assert stored == [key("zeke")]
    assert b"zeke" not in stored[0]


def test_at18_count_survives_an_app_restart(postgres, fake_directory):
    """3 failures through one app process (uvicorn), then the right password through another
    (this test process): refused, and this process's directory is never asked."""
    with running_app(postgres.env(app=True)) as url:
        for _ in range(3):
            _urllib_login(url, "zeke", "wrong-pw")
    assert h.count(postgres, "SELECT count(*) FROM login_attempts WHERE counts") == 3
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 401
    assert binds(fake_directory) == 0


def _urllib_login(url: str, username: str, password: str) -> str:
    import http.cookiejar
    import re

    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    with opener.open(f"{url}/login", timeout=10) as r:
        token = re.search(r'name="csrf_token" value="([^"]+)"', r.read().decode()).group(1)
    body = urllib.parse.urlencode({"username": username, "password": password, "csrf_token": token}).encode()
    try:
        with opener.open(urllib.request.Request(f"{url}/login", data=body), timeout=30) as r:
            return r.read().decode()
    except urllib.error.HTTPError as exc:
        return exc.read().decode()


def test_at18_ten_tries_at_the_same_moment_make_at_most_3_directory_calls(postgres, fake_directory):
    directory = Directory(directory_settings.load(), connect=fake_directory.connect)
    fake_directory.bind_delay_s = 0.3
    barrier = threading.Barrier(10)
    results = []

    def attempt():
        barrier.wait()
        results.append(auth.login(directory, "zeke", "wrong-pw"))

    threads = [threading.Thread(target=attempt) for _ in range(10)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(results) == 10
    assert all(r.user is None for r in results)
    assert 1 <= binds(fake_directory) <= 3
    reasons = [r[3] for r in h.audit(postgres)]
    assert len(reasons) == 10
    # The rest were refused without AD: rate limited, or "busy" (no free login slot).
    assert reasons.count("rate limited") + reasons.count(auth.BUSY) == 10 - binds(fake_directory)


def test_at18_ten_wrong_http_logins_at_once_reach_the_directory_at_most_3_times(postgres, fake_directory):
    fake_directory.bind_delay_s = 0.3
    clients = [h.client() for _ in range(10)]
    tokens = [h.login_token(c) for c in clients]
    barrier = threading.Barrier(10)
    statuses = []

    def attempt(c, token):
        barrier.wait()
        statuses.append(h.try_login(c, "zeke", "wrong-pw", token=token).status_code)

    threads = [threading.Thread(target=attempt, args=(c, t)) for c, t in zip(clients, tokens)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(statuses) == 10
    assert set(statuses) <= {401, 503}  # refused, or "unavailable" when no login slot is free
    assert 1 <= binds(fake_directory) <= 3


# ---------------- busy: no login slot or the username's lock is taken (req 9, 21) ----------------

def test_busy_when_no_login_slot_is_free(postgres, fake_directory, monkeypatch):
    import threading as _t

    monkeypatch.setattr(auth, "_login_slots", _t.BoundedSemaphore(1))
    assert auth._login_slots.acquire(blocking=False)  # the only slot is taken
    r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    assert r.status_code == 503
    assert h.UNAVAILABLE_HTML in r.text
    assert fake_directory.calls == []
    assert h.logged_in_sessions(postgres) == 0
    assert h.audit(postgres) == [("login", "zeke", False, auth.BUSY)]
    assert h.count(postgres, "SELECT count(*) FROM login_attempts") == 0


def test_busy_when_the_username_lock_is_held(postgres, fake_directory, monkeypatch):
    monkeypatch.setattr(auth, "LOCK_WAIT_S", 0.5)
    lock = auth._lock_id(auth._username_key("zeke"))
    with postgres.connect("app") as holder:
        holder.execute("SELECT pg_advisory_lock(%s)", (lock,))
        start = time.monotonic()
        r = h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
        assert time.monotonic() - start < 10
        assert r.status_code == 503 and h.UNAVAILABLE_HTML in r.text
        assert fake_directory.calls == []
        assert h.audit(postgres) == [("login", "zeke", False, auth.BUSY)]
        # Another username is not held up.
        assert h.try_login(h.client(), "testuser2", "testuser2-test-password-2").status_code == 303
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_busy_tries_do_not_count(postgres, fake_directory, monkeypatch):
    import threading as _t

    monkeypatch.setattr(auth, "_login_slots", _t.BoundedSemaphore(1))
    auth._login_slots.acquire(blocking=False)
    for _ in range(5):
        h.try_login(h.client(), "zeke", "wrong-pw")
    auth._login_slots.release()
    assert h.try_login(h.client(), "zeke", ZEKE_PASSWORD).status_code == 303


def test_login_slots_are_given_back_after_every_outcome(postgres, fake_directory):
    def boom(settings):
        raise RuntimeError("bug in the directory code")

    h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    h.try_login(h.client(), "zeke", "wrong")
    h.try_login(h.client(), "bad@name", "x")
    auth.login(Directory(directory_settings.load(), connect=boom), "testuser2", "pw")
    taken = [auth._login_slots.acquire(blocking=False) for _ in range(auth.LOGIN_SLOTS)]
    try:
        assert all(taken)
    finally:
        for ok in taken:
            if ok:
                auth._login_slots.release()


def test_unexpected_directory_error_is_unavailable_and_counts(postgres):
    def boom(settings):
        raise RuntimeError("bug in the directory code")

    result = auth.login(Directory(directory_settings.load(), connect=boom), "zeke", "Some-Pw-1")
    assert result.user is None and result.unavailable is True
    assert h.audit(postgres) == [("login", "zeke", False, "internal error")]
    assert h.count(postgres, "SELECT count(*) FROM login_attempts WHERE counts") == 1


def test_counted_failure_is_dated_when_ad_answered(postgres, fake_directory):
    """The failure's time is when the slow bind finished, not when it was asked (req 21)."""
    fake_directory.bind_delay_s = 1.5
    with postgres.connect("migration") as conn:
        before = conn.execute("SELECT clock_timestamp()").fetchone()[0]
    h.try_login(h.client(), "zeke", "wrong-pw")
    with postgres.connect("migration") as conn:
        (at,) = conn.execute("SELECT at FROM login_attempts WHERE counts").fetchone()
    assert at - before >= timedelta(seconds=1.4)


# ---------------- AT20: the audit log ----------------

AUDIT_PW = "Aud1t-Pw-9e7c41-<x>'\"&%"


def test_at20_entries_for_success_failures_rate_limit_and_logout(postgres, fake_directory):
    fake_directory.add(FakeAccount("locked", AUDIT_PW, uuid.uuid4(), bind_subcode="775"))
    c = h.client()
    assert h.try_login(c, "zeke", ZEKE_PASSWORD).status_code == 303
    token = csrf_from(c.get("/").text)
    c.post("/logout", data={"csrf_token": token})
    h.try_login(h.client(), "locked", AUDIT_PW)
    h.try_login(h.client(), "outsider", OUTSIDER_PASSWORD)
    h.try_login(h.client(), "nobody", AUDIT_PW)
    h.try_login(h.client(), "bad@name", AUDIT_PW)
    for _ in range(3):
        h.try_login(h.client(), "testuser2", AUDIT_PW)
    h.try_login(h.client(), "testuser2", AUDIT_PW)
    assert h.audit(postgres) == [
        ("login", "zeke", True, None),
        ("logout", "zeke", True, None),
        ("login", "locked", False, "account locked"),
        ("login", "outsider", False, "not in group"),
        ("login", "(unknown user)", False, "unknown user"),
        ("login", "(invalid username)", False, "invalid input"),
        ("login", "testuser2", False, "wrong password"),
        ("login", "testuser2", False, "wrong password"),
        ("login", "testuser2", False, "wrong password"),
        ("login", "testuser2", False, "rate limited"),
    ]


def test_at20_audit_time_is_the_database_clock(postgres):
    h.try_login(h.client(), "zeke", ZEKE_PASSWORD)
    with postgres.connect("migration") as conn:
        age = conn.execute("SELECT now() - at FROM login_audit").fetchone()[0]
    assert timedelta(0) <= age < timedelta(minutes=1)


def test_at20_app_user_cannot_back_date_an_audit_entry(postgres):
    with postgres.connect("app") as conn:
        conn.execute(
            "INSERT INTO login_audit (at, event, username, success, reason) "
            "VALUES ('2000-01-01T00:00:00Z', 'login', 'zeke', false, 'test')"
        )
        stored = conn.execute("SELECT now() - at FROM login_audit").fetchone()[0]
    assert stored < timedelta(minutes=1)


def test_at20_password_never_stored_anywhere(postgres, fake_directory):
    fake_directory.add(FakeAccount("audituser", AUDIT_PW, uuid.uuid4()))
    h.try_login(h.client(), "audituser", AUDIT_PW + "-wrong")
    h.try_login(h.client(), "audituser", AUDIT_PW)
    h.try_login(h.client(), "outsider", AUDIT_PW)
    h.try_login(h.client(), "zeke", AUDIT_PW * 20)  # over-long, refused before AD
    for table in ("login_audit", "sessions", "login_attempts"):
        stored = h.table_text(postgres, table)
        assert "Aud1t-Pw-9e7c41" not in stored, table
        assert "9e7c41" not in stored, table


def test_at20_password_never_in_app_log_output(postgres, fake_directory, caplog, capfd):
    fake_directory.add(FakeAccount("audituser", AUDIT_PW, uuid.uuid4()))
    caplog.set_level(logging.DEBUG)
    h.try_login(h.client(), "audituser", AUDIT_PW + "-wrong")
    h.try_login(h.client(), "audituser", AUDIT_PW)
    fake_directory.unreachable = True
    h.try_login(h.client(), "zeke", AUDIT_PW)
    out, err = capfd.readouterr()
    for text in (caplog.text, out, err):
        assert "9e7c41" not in text


def test_at20_password_never_in_server_process_output(postgres):
    """The real app in its own uvicorn process (fake directory): wrong and over-long passwords
    are typed; nothing it prints holds the password."""
    port = free_port()
    proc = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "tests.fake_server:app", "--host", "127.0.0.1", "--port", str(port),
         "--log-level", "debug"],
        cwd=ROOT, env=clean_env() | postgres.env(app=True),
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf-8", errors="replace",
    )
    url = f"http://127.0.0.1:{port}"
    try:
        deadline = time.monotonic() + 30
        while True:
            try:
                with urllib.request.urlopen(f"{url}/health", timeout=1):
                    break
            except OSError:
                if time.monotonic() > deadline or proc.poll() is not None:
                    raise AssertionError("app did not start")
                time.sleep(0.1)
        _urllib_login(url, "zeke", AUDIT_PW)
        _urllib_login(url, "nobody", AUDIT_PW)
        _urllib_login(url, "zeke", AUDIT_PW * 20)
        _urllib_login(url, AUDIT_PW, AUDIT_PW)
    finally:
        proc.terminate()
        try:
            out, _ = proc.communicate(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, _ = proc.communicate()
    assert "9e7c41" not in out


def test_at20_password_like_username_of_unknown_account_is_stored_as_unknown_user(postgres):
    h.try_login(h.client(), "hunter2-secret.pw", "pw")
    assert h.audit(postgres) == [("login", "(unknown user)", False, "unknown user")]
    assert "hunter2" not in h.table_text(postgres, "login_audit")


def test_at20_password_typed_as_invalid_username_is_stored_as_invalid(postgres):
    h.try_login(h.client(), "My$ecretPa55!", "pw")
    assert h.audit(postgres) == [("login", "(invalid username)", False, "invalid input")]
    assert "ecretPa55" not in h.table_text(postgres, "login_audit")


def test_at20_audit_entry_has_no_session_id_or_cookie(postgres):
    c = h.client()
    h.try_login(c, "zeke", ZEKE_PASSWORD)
    cookie = h.session_cookie(c)
    assert cookie[:20] not in h.table_text(postgres, "login_audit")


# ---------------- AT21: audit retention ----------------

def _audit_entries_aged(postgres, *days: float) -> None:
    """One audit entry per age, added by the app user and aged by the table owner."""
    with postgres.connect("app") as conn:
        for d in days:
            conn.execute(
                "INSERT INTO login_audit (event, username, success, reason) VALUES ('login', %s, false, 'test')",
                (f"age{str(d).replace('.', '_')}",),
            )
    with postgres.connect("migration") as conn:
        for d in days:
            conn.execute(
                "UPDATE login_audit SET at = now() - make_interval(secs => %s) WHERE username = %s",
                (d * 86400, f"age{str(d).replace('.', '_')}"),
            )


def _remaining(postgres) -> list[str]:
    with postgres.connect("migration") as conn:
        return sorted(r[0] for r in conn.execute("SELECT username FROM login_audit"))


def test_at21_purge_deletes_only_entries_older_than_90_days(postgres):
    _audit_entries_aged(postgres, 0, 1, 89, 89.9, 90.01, 91, 400)
    with postgres.connect("app") as conn:
        removed = conn.execute("SELECT purge_old_login_audit()").fetchone()[0]
    assert removed == 3
    assert _remaining(postgres) == ["age0", "age1", "age89", "age89_9"]


def test_at21_daily_maintenance_runs_the_purge(postgres, monkeypatch):
    _audit_entries_aged(postgres, 5, 120)
    auth.maintenance()
    assert _remaining(postgres) == ["age5"]


def test_at21_maintenance_runs_on_a_request_when_due(postgres, monkeypatch):
    _audit_entries_aged(postgres, 5, 120)
    monkeypatch.setattr(auth, "_next_maintenance", 0.0)
    h.client().get("/login")
    assert _remaining(postgres) == ["age5"]


def test_at21_maintenance_runs_at_most_once_a_day(postgres, monkeypatch):
    monkeypatch.setattr(auth, "_next_maintenance", 0.0)
    h.client().get("/login")
    _audit_entries_aged(postgres, 120)
    h.client().get("/login")
    assert _remaining(postgres) == ["age120"]


def test_at21_purge_function_is_locked_down(postgres):
    with postgres.connect("superuser") as conn:
        row = conn.execute(
            "SELECT p.prosecdef, p.proconfig, p.pronargs, r.rolname, "
            "has_function_privilege(%s, p.oid, 'EXECUTE'), "
            "EXISTS (SELECT 1 FROM aclexplode(p.proacl) a WHERE a.grantee = 0) "
            "FROM pg_proc p JOIN pg_roles r ON r.oid = p.proowner WHERE p.proname = 'purge_old_login_audit'",
            (postgres.app_user,),
        ).fetchall()
    assert len(row) == 1
    secdef, config, nargs, owner, app_can_run, public_can_run = row[0]
    assert secdef is True
    assert any(c.startswith("search_path=") for c in config)
    assert nargs == 0
    assert owner == postgres.migration_user
    assert app_can_run is True
    assert public_can_run is False


def test_at21_another_role_cannot_run_the_purge(postgres):
    with postgres.connect("superuser") as conn:
        conn.execute("DROP ROLE IF EXISTS tf_outsider_role")
        conn.execute("CREATE ROLE tf_outsider_role")
        try:
            assert conn.execute(
                "SELECT has_function_privilege('tf_outsider_role', 'purge_old_login_audit()', 'EXECUTE')"
            ).fetchone()[0] is False
        finally:
            conn.execute("DROP ROLE tf_outsider_role")


def test_at21_purge_takes_no_input(postgres):
    with postgres.connect("app") as conn:
        with pytest.raises(psycopg.errors.UndefinedFunction):
            conn.execute("SELECT purge_old_login_audit(1)")
