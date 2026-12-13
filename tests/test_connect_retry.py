"""One-off tools wait for the database (DB_CONNECT_WAIT_SECONDS).

create_db_users, Alembic and scripts/copy_tasks.py retry their first connection while the
database can't be reached (no answer, refused, still starting up), pausing 3 seconds between
attempts, as long as the pause plus one more full attempt (5 s limit) still fits inside
DB_CONNECT_WAIT_SECONDS. Each retry prints one line to stderr, without the
password. Anything waiting can't fix (wrong password, missing database, a bug) fails at once.
The variable is unset by default (no waiting), and the app itself never waits.

Unit tests use a fake clock and fake sleep, so they never really wait. The subprocess tests
run the real tools against a port with nothing listening, a listener that never answers, the
shared throwaway Postgres, and one Postgres container that starts a few seconds late.
"""
import re
import secrets
import socket
import subprocess
import sys
import time

import psycopg
import pytest
import sqlalchemy.exc
from psycopg import errors as pg_errors

from app import settings
from tests.conftest import POSTGRES_IMAGE, ROOT, clean_env, run_tool, stop_postgres
from tests.startup_helpers import (
    assert_no_password,
    distinctive_password,
    free_port,
    run_app_until_exit,
)

VAR = "DB_CONNECT_WAIT_SECONDS"
PAUSE = settings.CONNECT_RETRY_PAUSE_S


# ---------- fakes ----------

class FakeTime:
    """A clock that only moves when sleep() is called (or a fake attempt takes time)."""

    def __init__(self, start: float = 1000.0):
        self.now = start
        self.start = start
        self.sleeps: list[float] = []

    def clock(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class FakeConnect:
    """connect(): fails with each exception in `failures` in turn, then returns `result`.
    Records when each attempt started; each attempt takes `attempt_s` fake seconds."""

    def __init__(self, fake_time: FakeTime, failures, result="CONNECTION", attempt_s: float = 0.0):
        self.time = fake_time
        self.failures = list(failures)
        self.result = result
        self.attempt_s = attempt_s
        self.started_at: list[float] = []

    def __call__(self):
        self.started_at.append(self.time.now - self.time.start)
        self.time.now += self.attempt_s
        if self.failures:
            raise self.failures.pop(0)
        return self.result


class AlwaysFail(FakeConnect):
    def __init__(self, fake_time: FakeTime, make_exc, attempt_s: float = 0.0):
        super().__init__(fake_time, [], attempt_s=attempt_s)
        self.make_exc = make_exc
        self.raised: list[BaseException] = []

    def __call__(self):
        self.started_at.append(self.time.now - self.time.start)
        self.time.now += self.attempt_s
        exc = self.make_exc()
        self.raised.append(exc)
        raise exc


def db(password: str = "unit-test-pw", name: str = "taskforge", host: str = "db.example", user: str = "migrator"):
    return settings.DatabaseSettings(host, 5432, name, user, password)


REFUSED = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    "Connection refused\n\tIs the server running on that host and accepting TCP/IP connections?"
)
WRONG_PASSWORD = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    'FATAL:  password authentication failed for user "migrator"'
)
MISSING_DATABASE = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    'FATAL:  database "taskforge" does not exist'
)
UNKNOWN_ROLE = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    'FATAL:  role "migrator" does not exist'
)
NO_HBA_ENTRY = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    'FATAL:  no pg_hba.conf entry for host "10.0.0.9", user "migrator", database "taskforge", no encryption'
)
NO_CONNECT_PERMISSION = (
    'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
    'FATAL:  permission denied for database "postgres"\nDETAIL:  User does not have CONNECT privilege.'
)


def unreachable(message: str = REFUSED) -> psycopg.OperationalError:
    # What psycopg raises for every failed connect: an OperationalError without a sqlstate;
    # only the message tells "refused" apart from "wrong password".
    return psycopg.OperationalError(message)


def wrapped(orig: BaseException) -> sqlalchemy.exc.OperationalError:
    # What SQLAlchemy's engine.connect() raises: its own error, with the driver's in .orig.
    return sqlalchemy.exc.OperationalError("connect", None, orig)


def retry_lines(err: str, prefix: str) -> list[str]:
    return [line for line in err.splitlines() if line.startswith(f"{prefix}: attempt ")]


def run_retry(connect, wait_s, fake_time, *, db_settings=None, prefix="alembic"):
    return settings.connect_with_retry(
        connect, db_settings or db(), prefix, wait_s, sleep=fake_time.sleep, clock=fake_time.clock
    )


# ---------- connect_with_retry: normal case ----------

def test_success_on_first_try_prints_nothing_and_never_sleeps(capsys):
    t = FakeTime()
    connect = FakeConnect(t, [])
    assert run_retry(connect, 60, t) == "CONNECTION"
    assert connect.started_at == [0]
    assert t.sleeps == []
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""


@pytest.mark.parametrize("failures", [1, 2, 5])
def test_fails_n_times_then_succeeds(capsys, failures):
    t = FakeTime()
    result = object()
    connect = FakeConnect(t, [unreachable(f"Connection refused #{i}") for i in range(failures)], result=result)
    assert run_retry(connect, 60, t, prefix="create_db_users") is result
    assert t.sleeps == [PAUSE] * failures
    assert connect.started_at == [PAUSE * i for i in range(failures + 1)]
    out = capsys.readouterr()
    assert out.out == ""  # retry lines go to stderr only
    lines = out.err.splitlines()
    assert len(lines) == failures
    for i, line in enumerate(lines, start=1):
        assert line == (
            f"create_db_users: attempt {i}: Could not connect to database 'taskforge' on db.example:5432 "
            f"as user 'migrator': Connection refused #{i - 1}. Trying again in {PAUSE}s (gives up after 60s)."
        )


def test_retry_line_joins_multiline_driver_message(capsys):
    t = FakeTime()
    run_retry(FakeConnect(t, [unreachable()]), 60, t)
    (line,) = capsys.readouterr().err.splitlines()
    assert "failed: Connection refused Is the server running on that host and accepting TCP/IP connections?. Trying again" in line


def test_pause_is_three_seconds():
    assert PAUSE == 3
    assert settings.CONNECT_ATTEMPT_TIMEOUT_S == 5


# ---------- connect_with_retry: giving up ----------

# Instant failures at t = 0, 3, 6, ...: a retry happens only while t + 3 (pause) + 5 (one more
# full attempt) <= wait_s. So nothing below 8 s retries; 8 gives attempts at 0 and 3; 12 at
# 0, 3, 6; 14 at 0, 3, 6, 9; 60 at 0, 3, ..., 54 (19 attempts).
@pytest.mark.parametrize(
    "wait_s,attempts",
    [(0, 1), (2, 1), (3, 1), (6, 1), (7, 1), (8, 2), (10, 2), (11, 3), (12, 3), (14, 4), (60, 19), (600, 199)],
)
def test_gives_up_at_deadline_and_reraises_last_error(capsys, wait_s, attempts):
    t = FakeTime()
    connect = AlwaysFail(t, lambda: unreachable())
    with pytest.raises(psycopg.OperationalError) as info:
        run_retry(connect, wait_s, t)
    assert len(connect.started_at) == attempts
    assert info.value is connect.raised[-1]  # the original exception object, unchanged
    assert t.sleeps == [PAUSE] * (attempts - 1)
    # Every attempt, with its full 5 s limit, fits inside the wait.
    assert all(start + settings.CONNECT_ATTEMPT_TIMEOUT_S <= max(wait_s, 5) for start in connect.started_at)
    assert connect.started_at == [PAUSE * i for i in range(attempts)]
    lines = retry_lines(capsys.readouterr().err, "alembic")
    assert [int(re.search(r"attempt (\d+):", line).group(1)) for line in lines] == list(range(1, attempts))
    assert all(f"(gives up after {wait_s}s)." in line for line in lines)


def test_reraises_the_sqlalchemy_wrapper_not_the_driver_error():
    t = FakeTime()
    connect = AlwaysFail(t, lambda: wrapped(unreachable()))
    with pytest.raises(sqlalchemy.exc.OperationalError) as info:
        run_retry(connect, 6, t)
    assert info.value is connect.raised[-1]


def test_slow_attempts_count_against_the_deadline(capsys):
    # Each attempt hangs for the full 5 s limit: 8 s per round. Attempt k fails at 8(k-1) + 5
    # and is retried while that + 8 <= 60, so attempts start at 0, 8, ..., 48 (seven) and the
    # last one ends at 53 s: the whole wait stays within 60 s.
    t = FakeTime()
    connect = AlwaysFail(
        t, lambda: pg_errors.ConnectionTimeout("connection timeout expired"),
        attempt_s=settings.CONNECT_ATTEMPT_TIMEOUT_S,
    )
    with pytest.raises(pg_errors.ConnectionTimeout):
        run_retry(connect, 60, t)
    assert connect.started_at == [8 * i for i in range(7)]
    assert t.now - t.start == 53
    assert len(retry_lines(capsys.readouterr().err, "alembic")) == 6


@pytest.mark.parametrize("wait_s", [0, 1, 5, 7, 8, 9, 13, 14, 30, 60, 61, 599, 600])
@pytest.mark.parametrize("attempt_s", [0, 0.5, 2, 5])
def test_whole_wait_never_runs_past_wait_s(wait_s, attempt_s):
    t = FakeTime()
    connect = AlwaysFail(t, lambda: unreachable(), attempt_s=attempt_s)
    with pytest.raises(psycopg.OperationalError):
        run_retry(connect, wait_s, t)
    # The first attempt always happens; after that, nothing runs past wait_s.
    assert t.now - t.start <= max(wait_s, attempt_s)


def test_wait_below_eight_seconds_never_retries(capsys):
    t = FakeTime()
    connect = FakeConnect(t, [unreachable()])
    with pytest.raises(psycopg.OperationalError):
        run_retry(connect, 7, t)
    assert len(connect.started_at) == 1
    assert capsys.readouterr().err == ""


def test_wait_zero_never_retries_even_a_retryable_error(capsys):
    t = FakeTime()
    connect = FakeConnect(t, [unreachable()])
    with pytest.raises(psycopg.OperationalError):
        run_retry(connect, 0, t)
    assert connect.started_at == [0]
    assert t.sleeps == []
    assert capsys.readouterr().err == ""


def test_real_clock_and_sleep_are_the_defaults():
    import inspect
    params = inspect.signature(settings.connect_with_retry).parameters
    assert params["sleep"].default is time.sleep
    assert params["clock"].default is time.monotonic


# ---------- which errors are retried ----------

NOT_RETRYABLE = {
    "wrong-password": lambda: unreachable(WRONG_PASSWORD),
    "missing-database": lambda: unreachable(MISSING_DATABASE),
    "unknown-role": lambda: unreachable(UNKNOWN_ROLE),
    "no-pg-hba-entry": lambda: unreachable(NO_HBA_ENTRY),
    "no-connect-permission": lambda: unreachable(NO_CONNECT_PERMISSION),
    "empty-message": lambda: unreachable(""),
    "sqlalchemy-wraps-wrong-password-text": lambda: wrapped(unreachable(WRONG_PASSWORD)),
    "sqlalchemy-wraps-missing-database-text": lambda: wrapped(unreachable(MISSING_DATABASE)),
    "value-error-saying-refused": lambda: ValueError("Connection refused"),
    "os-error-saying-refused": lambda: ConnectionRefusedError("Connection refused"),
    "programming-error-saying-refused": lambda: psycopg.ProgrammingError("Connection refused"),
    "sqlalchemy-wraps-value-error-saying-refused": lambda: sqlalchemy.exc.DBAPIError(
        "connect", None, ValueError("Connection refused")
    ),
    "sqlalchemy-argument-error-saying-refused": lambda: sqlalchemy.exc.ArgumentError("Connection refused"),
    "wrong-password-28P01": lambda: pg_errors.InvalidPassword("password authentication failed"),
    "no-such-role-28000": lambda: pg_errors.InvalidAuthorizationSpecification('role "x" does not exist'),
    "missing-database-3D000": lambda: pg_errors.InvalidCatalogName('database "x" does not exist'),
    "too-many-connections-53300": lambda: pg_errors.TooManyConnections("too many clients"),
    "psycopg-programming-error": lambda: psycopg.ProgrammingError("bad"),
    "psycopg-interface-error": lambda: psycopg.InterfaceError("bad"),
    "value-error": lambda: ValueError("bad host"),
    "type-error": lambda: TypeError("wrong type"),
    "key-error": lambda: KeyError("x"),
    "os-error": lambda: OSError("disk"),
    "sqlalchemy-wraps-wrong-password": lambda: wrapped(pg_errors.InvalidPassword("password authentication failed")),
    "sqlalchemy-wraps-missing-database": lambda: wrapped(pg_errors.InvalidCatalogName("no db")),
    "sqlalchemy-wraps-value-error": lambda: sqlalchemy.exc.DBAPIError("connect", None, ValueError("x")),
    "sqlalchemy-argument-error": lambda: sqlalchemy.exc.ArgumentError("bad url"),
}


@pytest.mark.parametrize("make_exc", NOT_RETRYABLE.values(), ids=NOT_RETRYABLE.keys())
def test_non_retryable_errors_raise_at_once_without_output(capsys, make_exc):
    t = FakeTime()
    connect = AlwaysFail(t, make_exc)
    with pytest.raises(type(connect.make_exc())) as info:
        run_retry(connect, 60, t)
    assert info.value is connect.raised[0]
    assert len(connect.started_at) == 1
    assert t.sleeps == []
    out = capsys.readouterr()
    assert out.out == "" and out.err == ""
    assert settings.worth_retrying(make_exc()) is False


CONNECT_FAILED = 'connection failed: connection to server at "db.example" (10.0.0.5), port 5432 failed: '
RETRYABLE = {
    "refused-windows": lambda: unreachable(REFUSED.replace("Connection refused", "Connection refused (0x0000274D/10061)")),
    "refused-linux": lambda: unreachable(REFUSED),
    "no-route": lambda: unreachable(CONNECT_FAILED + "No route to host"),
    "network-unreachable": lambda: unreachable(CONNECT_FAILED + "Network is unreachable"),
    "host-unreachable": lambda: unreachable(CONNECT_FAILED + "Host is unreachable"),
    "timed-out": lambda: unreachable(CONNECT_FAILED + "Connection timed out"),
    "timeout-expired": lambda: unreachable("connection timeout expired"),
    "connection-timeout-class": lambda: pg_errors.ConnectionTimeout("connection timeout expired"),
    "connection-timeout-class-no-message": lambda: pg_errors.ConnectionTimeout(""),
    "dns-failed": lambda: unreachable('connection is bad: failed to resolve host "db.example": [Errno 11001] getaddrinfo failed'),
    "dns-libpq": lambda: unreachable('could not translate host name "postgres" to address: Name or service not known'),
    "starting-up": lambda: unreachable(CONNECT_FAILED + "FATAL:  the database system is starting up"),
    "not-yet-accepting": lambda: unreachable(
        CONNECT_FAILED + "FATAL:  the database system is not yet accepting connections\nDETAIL:  Consistent recovery state has not been yet reached."
    ),
    "closed-unexpectedly": lambda: unreachable(
        CONNECT_FAILED + "server closed the connection unexpectedly\n\tThis probably means the server terminated abnormally"
    ),
    "sqlalchemy-wraps-refused": lambda: wrapped(unreachable()),
    "sqlalchemy-wraps-starting-up": lambda: wrapped(unreachable("FATAL:  the database system is starting up")),
    "sqlalchemy-wraps-connection-timeout": lambda: wrapped(pg_errors.ConnectionTimeout("connection timeout expired")),
}


@pytest.mark.parametrize("text", settings.UNREACHABLE_MESSAGES)
def test_every_unreachable_message_is_retried(text):
    assert settings.worth_retrying(unreachable(CONNECT_FAILED + text)) is True
    assert settings.worth_retrying(wrapped(unreachable(text))) is True


@pytest.mark.parametrize("make_exc", RETRYABLE.values(), ids=RETRYABLE.keys())
def test_retryable_errors_are_retried(capsys, make_exc):
    t = FakeTime()
    connect = FakeConnect(t, [make_exc(), make_exc()])
    assert run_retry(connect, 60, t) == "CONNECTION"
    assert len(connect.started_at) == 3
    assert len(retry_lines(capsys.readouterr().err, "alembic")) == 2
    assert settings.worth_retrying(make_exc()) is True


def test_retryable_then_non_retryable_stops_at_the_second(capsys):
    t = FakeTime()
    # The server came up, then refused the login: stop there.
    connect = FakeConnect(t, [unreachable(), unreachable(WRONG_PASSWORD), unreachable()])
    with pytest.raises(psycopg.OperationalError, match="password authentication failed"):
        run_retry(connect, 60, t)
    assert len(connect.started_at) == 2
    assert len(retry_lines(capsys.readouterr().err, "alembic")) == 1


def test_keyboard_interrupt_is_not_swallowed():
    t = FakeTime()
    connect = AlwaysFail(t, KeyboardInterrupt)
    with pytest.raises(KeyboardInterrupt):
        run_retry(connect, 60, t)
    assert len(connect.started_at) == 1


# ---------- passwords and hostile text in retry lines ----------

@pytest.mark.parametrize("wrap", [False, True], ids=["psycopg", "sqlalchemy"])
def test_password_never_in_retry_lines_even_if_driver_says_it(capsys, wrap):
    pw = distinctive_password()

    def make():
        exc = unreachable(f"{REFUSED} password={pw} host=db.example\n{pw}")
        return wrapped(exc) if wrap else exc

    t = FakeTime()
    connect = AlwaysFail(t, make)
    with pytest.raises(Exception):
        run_retry(connect, 60, t, db_settings=db(password=pw))
    out = capsys.readouterr()
    assert len(retry_lines(out.err, "alembic")) == 18
    assert "***" in out.err
    assert_no_password(out.out + out.err, pw)


@pytest.mark.parametrize(
    "name",
    [
        "taskforge'; DROP TABLE tasks; --",
        "<script>alert(1)</script>",
        "n" * 5000,
    ],
    ids=["sql", "html", "too-long"],
)
def test_hostile_database_name_is_only_text_in_retry_lines(capsys, name):
    t = FakeTime()
    run_retry(FakeConnect(t, [unreachable()]), 60, t, db_settings=db(name=name))
    (line,) = capsys.readouterr().err.splitlines()
    assert repr(name) in line  # shown quoted, as plain text, on one line


# ---------- connect_wait_seconds ----------

@pytest.mark.parametrize("value", [None, "", "   ", "\t\n"], ids=["unset", "empty", "spaces", "tab-newline"])
def test_wait_unset_or_blank_is_zero(monkeypatch, value):
    if value is None:
        monkeypatch.delenv(VAR, raising=False)
    else:
        monkeypatch.setenv(VAR, value)
    assert settings.connect_wait_seconds() == 0


@pytest.mark.parametrize("value,expected", [("0", 0), ("60", 60), ("600", 600), (" 60 ", 60), ("7", 7)])
def test_wait_valid_values(monkeypatch, value, expected):
    monkeypatch.setenv(VAR, value)
    assert settings.connect_wait_seconds() == expected


@pytest.mark.parametrize(
    "value",
    [
        "601", "999", "-1", "+5", "1.5", "abc", "٣", "６０", "1e3", "0x10", "6 0", "60s",
        "9" * 4, "9" * 100, "9" * 30_000,
        "60; DROP TABLE tasks", "<script>alert(1)</script>",
    ],
    ids=[
        "601", "999", "negative", "plus", "decimal", "word", "arabic-digit", "fullwidth-digits", "exponent",
        "hex", "inner-space", "unit", "4-digits", "100-digits", "30000-digits", "sql", "html",
    ],
)
def test_wait_invalid_values_raise_naming_the_variable(monkeypatch, value):
    monkeypatch.setenv(VAR, value)
    start = time.perf_counter()
    with pytest.raises(settings.SettingsError) as info:
        settings.connect_wait_seconds()
    assert time.perf_counter() - start < 1.0
    message = str(info.value)
    assert VAR in message
    assert "0 to 600" in message
    if len(value) > 50:
        assert value not in message  # a huge value is not echoed back


def test_connect_args_set_a_time_limit_only_when_waiting():
    assert settings.connect_args(0) == {}
    assert settings.connect_args(60) == {"connect_timeout": 5}
    assert settings.connect_args(1) == {"connect_timeout": 5}


# ---------- real tools: nothing listening ----------

# (command, login settings, prefix of retry lines, start of the final error)
TOOLS = {
    "alembic": (["alembic", "upgrade", "head"], "migration", "alembic", "alembic: Could not connect"),
    "create_db_users": (["app.create_db_users"], "superuser", "create_db_users", "create_db_users: Could not connect"),
    "copy_tasks": (
        ["scripts.copy_tasks", "move-id-counter"], "migration", "copy_tasks",
        "copy_tasks move-id-counter: FAILED: Could not connect",
    ),
}
PASSWORD_VAR = {"migration": "DB_MIGRATION_PASSWORD", "superuser": "POSTGRES_PASSWORD"}


def tool_env(postgres, login: str, **overrides) -> dict:
    env = postgres.env(superuser=True) if login == "superuser" else postgres.env(migration=True)
    return env | overrides


def timed_run(args, env):
    start = time.monotonic()
    r = run_tool(args, env, check=False)
    return r, time.monotonic() - start


@pytest.mark.parametrize("tool", TOOLS.keys())
def test_tool_retries_then_gives_up_when_nothing_listens(postgres, tool):
    args, login, prefix, final = TOOLS[tool]
    pw = distinctive_password()
    env = tool_env(postgres, login, DB_PORT=str(free_port()), **{PASSWORD_VAR[login]: pw, VAR: "12"})
    r, elapsed = timed_run(args, env)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    lines = retry_lines(r.stderr, prefix)
    assert lines, f"no retry lines:\n{r.stderr[-2000:]}"
    for i, line in enumerate(lines, start=1):
        assert line.startswith(f"{prefix}: attempt {i}: Could not connect to database ")
        assert line.endswith(f"Trying again in {PAUSE}s (gives up after 12s).")
    assert final in r.stderr
    assert r.stderr.rstrip().splitlines()[-1].startswith(final)
    # Waited at most 12 s (plus Python start-up), at least one 3 s pause; not 60 and not 0.
    assert 3 <= elapsed < 20, f"took {elapsed:.1f}s"
    assert_no_password(out, pw, postgres.superuser_password, postgres.migration_password, postgres.app_password)


@pytest.mark.parametrize("tool", TOOLS.keys())
def test_tool_without_the_variable_fails_at_once(postgres, tool):
    args, login, prefix, final = TOOLS[tool]
    pw = distinctive_password()
    env = tool_env(postgres, login, DB_PORT=str(free_port()), **{PASSWORD_VAR[login]: pw})
    r, elapsed = timed_run(args, env)
    assert r.returncode != 0
    assert final in r.stderr
    assert "attempt" not in r.stdout + r.stderr
    assert elapsed < 15, f"took {elapsed:.1f}s"
    assert_no_password(r.stdout + r.stderr, pw)


@pytest.mark.parametrize("tool", TOOLS.keys())
@pytest.mark.parametrize("value", ["abc", "601", "-1", "60; DROP TABLE tasks", "<b>60</b>", "9" * 10000])
def test_tool_with_invalid_wait_fails_clearly(postgres, tool, value):
    args, login, prefix, _ = TOOLS[tool]
    pw = distinctive_password()
    # Pointed at a port with nothing listening: the setting must be refused before any attempt.
    env = tool_env(postgres, login, DB_PORT=str(free_port()), **{PASSWORD_VAR[login]: pw, VAR: value})
    r, elapsed = timed_run(args, env)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert f"{VAR} must be a whole number of seconds from 0 to 600" in out
    assert "Could not connect" not in out
    assert "attempt" not in out
    assert elapsed < 15
    assert_no_password(out, pw)


def test_alembic_attempt_time_limit_stops_a_silent_server(postgres):
    """A blocked connection may hang instead of being refused. A listener that accepts but
    never answers must not hang the tool: each attempt gives up after 5 s, and that timeout
    is retried. With 14 s: attempt 1 ends at ~5 s, 5 + 3 + 5 <= 14 so one retry, attempt 2
    ends at ~13 s, then it stops."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen(16)
        port = listener.getsockname()[1]
        pw = distinctive_password()
        env = postgres.env(migration=True) | {"DB_PORT": str(port), "DB_MIGRATION_PASSWORD": pw, VAR: "14"}
        r, elapsed = timed_run(["alembic", "upgrade", "head"], env)
    assert r.returncode != 0
    assert "alembic: Could not connect" in r.stderr
    lines = retry_lines(r.stderr, "alembic")
    assert len(lines) == 1, r.stderr[-2000:]
    assert "timeout expired" in lines[0]
    assert 9 <= elapsed < 25, f"took {elapsed:.1f}s"
    assert_no_password(r.stdout + r.stderr, pw)


def test_app_never_waits_even_with_the_variable_set(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_PORT": str(free_port()), "DB_APP_PASSWORD": pw, VAR: "60"}
    start = time.monotonic()
    code, out = run_app_until_exit(env)
    elapsed = time.monotonic() - start
    assert code is not None and code != 0
    assert "Could not connect" in out
    assert "attempt" not in out
    assert elapsed < 30, f"took {elapsed:.1f}s"
    assert_no_password(out, pw)


# ---------- real server: what must NOT be retried, and normal runs ----------

def assert_failed_fast_without_retry(r, elapsed, prefix, *passwords):
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "Could not connect" in out
    assert retry_lines(r.stderr, prefix) == [], (
        "a refusal from a running server was retried:\n" + "\n".join(retry_lines(r.stderr, prefix)[:3])
    )
    assert elapsed < 15, f"took {elapsed:.1f}s"
    assert_no_password(out, *passwords)


def test_alembic_wrong_password_is_not_retried_with_wait_60(postgres):
    pw = distinctive_password()
    env = postgres.env(migration=True) | {"DB_MIGRATION_PASSWORD": pw, VAR: "60"}
    r, elapsed = timed_run(["alembic", "upgrade", "head"], env)
    assert_failed_fast_without_retry(r, elapsed, "alembic", pw, postgres.migration_password)


def test_create_db_users_wrong_password_is_not_retried(postgres):
    pw = distinctive_password()
    env = postgres.env(superuser=True) | {"POSTGRES_PASSWORD": pw, VAR: "60"}
    r, elapsed = timed_run(["app.create_db_users"], env)
    assert_failed_fast_without_retry(
        r, elapsed, "create_db_users", pw, postgres.superuser_password, postgres.migration_password,
        postgres.app_password,
    )


def test_copy_tasks_wrong_password_is_not_retried(postgres):
    pw = distinctive_password()
    env = postgres.env(migration=True) | {"DB_MIGRATION_PASSWORD": pw, VAR: "60"}
    r, elapsed = timed_run(["scripts.copy_tasks", "move-id-counter"], env)
    assert_failed_fast_without_retry(r, elapsed, "copy_tasks", pw, postgres.migration_password)


@pytest.mark.parametrize(
    "overrides",
    [
        {"DB_NAME": "no_such_database"},
        {"DB_NAME": "x'; DROP TABLE tasks; --"},
        {"DB_MIGRATION_USER": "nobody_here"},
        {"DB_MIGRATION_USER": "<script>alert(1)</script>"},
        {"DB_NAME": "postgres"},
    ],
    ids=["missing-db", "sql-db-name", "unknown-user", "html-user", "no-connect-privilege"],
)
def test_alembic_refusals_from_a_running_server_are_not_retried(postgres, overrides):
    env = postgres.env(migration=True) | overrides | {VAR: "60"}
    r, elapsed = timed_run(["alembic", "upgrade", "head"], env)
    assert_failed_fast_without_retry(r, elapsed, "alembic", postgres.migration_password)
    with postgres.connect("app") as conn:  # the tasks table is untouched
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_alembic_reachable_with_wait_set_succeeds_without_retry_lines(postgres):
    env = postgres.env(migration=True) | {VAR: "60"}
    r, elapsed = timed_run(["alembic", "upgrade", "head"], env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "attempt" not in r.stdout + r.stderr
    assert elapsed < 30
    assert_no_password(r.stdout + r.stderr, postgres.migration_password)


def test_copy_tasks_reachable_with_wait_set_succeeds_without_retry_lines(postgres):
    env = postgres.env(migration=True) | {VAR: "60"}
    r, _ = timed_run(["scripts.copy_tasks", "move-id-counter"], env)
    assert r.returncode == 0, r.stderr[-2000:]
    assert "attempt" not in r.stdout + r.stderr


# ---------- real server that starts a few seconds late ----------

def test_tools_wait_for_a_database_that_starts_late():
    """create_db_users starts first, with DB_CONNECT_WAIT_SECONDS=60, pointed at a port where
    nothing listens yet. A few seconds later a throwaway Postgres starts on that port. The tool
    retries, then connects and creates the users. Alembic and the copy script then run with the
    variable set and connect on the first try."""
    port = free_port()
    name = f"taskforge-test-pg-{secrets.token_hex(4)}"
    super_pw, mig_pw, app_pw = (distinctive_password() for _ in range(3))
    location = {"DB_HOST": "127.0.0.1", "DB_PORT": str(port), "DB_NAME": "taskforge_test", VAR: "60"}
    users_env = location | {
        "POSTGRES_USER": "postgres", "POSTGRES_PASSWORD": super_pw,
        "DB_MIGRATION_USER": "taskforge_migrator", "DB_MIGRATION_PASSWORD": mig_pw,
        "DB_APP_USER": "taskforge_app", "DB_APP_PASSWORD": app_pw,
    }
    tool = subprocess.Popen(
        [sys.executable, "-m", "app.create_db_users"], cwd=ROOT, env=clean_env() | users_env,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    started = False
    try:
        time.sleep(4)  # let it fail and retry at least once before the server exists
        subprocess.run(
            ["docker", "run", "-d", "--rm", "--name", name,
             "-e", "POSTGRES_PASSWORD", "-e", "POSTGRES_DB=taskforge_test",
             "--tmpfs", "/var/lib/postgresql", "-p", f"127.0.0.1:{port}:5432", POSTGRES_IMAGE],
            env={**clean_env(), "POSTGRES_PASSWORD": super_pw}, check=True, capture_output=True, timeout=300,
        )
        started = True
        out, err = tool.communicate(timeout=90)
        assert tool.returncode == 0, err[-2000:]
        lines = retry_lines(err, "create_db_users")
        assert lines, "create_db_users never retried"
        assert lines[0].startswith("create_db_users: attempt 1: Could not connect to database 'taskforge_test'")
        assert "created 'taskforge_migrator' (migrations) and 'taskforge_app' (app)" in out
        assert_no_password(out + err, super_pw, mig_pw, app_pw)

        mig_env = location | {"DB_MIGRATION_USER": "taskforge_migrator", "DB_MIGRATION_PASSWORD": mig_pw}
        for args, prefix in ((["alembic", "upgrade", "head"], "alembic"),
                             (["scripts.copy_tasks", "move-id-counter"], "copy_tasks")):
            r = run_tool(args, mig_env, check=False)
            assert r.returncode == 0, r.stderr[-2000:]
            assert retry_lines(r.stderr, prefix) == []
            assert_no_password(r.stdout + r.stderr, super_pw, mig_pw, app_pw)

        with psycopg.connect(host="127.0.0.1", port=port, dbname="taskforge_test",
                             user="taskforge_app", password=app_pw) as conn:
            assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0
    finally:
        if tool.poll() is None:
            tool.kill()
            tool.communicate()
        if started:
            stop_postgres(name)
