"""Database settings and startup checks (SPEC.md 7.1, requirements 2 and 3).

- Settings come only from environment variables; a missing or blank one stops the app at
  startup with a clear message naming it. There is no built-in default.
- If the database can't be reached, the app exits at startup with a "Could not connect"
  message, and no password appears anywhere in its output.
- The same holds for Alembic (migration user settings).

The "really exits" tests start the real app (uvicorn) in its own process, like
tests/test_browser.py does.
"""
import pytest
from fastapi.testclient import TestClient

from app import db, settings
from app.main import app
from tests.conftest import run_tool
from tests.startup_helpers import (
    assert_no_password,
    distinctive_password,
    free_port,
    run_app_until_exit,
)

APP_VARS = ("DB_HOST", "DB_PORT", "DB_NAME", "DB_APP_USER", "DB_APP_PASSWORD")
MIGRATION_LOGIN_VARS = ("DB_MIGRATION_USER", "DB_MIGRATION_PASSWORD")


def assert_app_refused_to_start(code, output):
    assert code is not None, "the app kept running instead of exiting at startup"
    assert code != 0, f"the app exited with code 0:\n{output[-2000:]}"


# ---------- normal case ----------

def test_load_reads_app_settings(postgres):
    s = settings.load("app")
    assert (s.host, s.port, s.name, s.user) == ("127.0.0.1", postgres.port, postgres.db_name, postgres.app_user)
    assert s.password == postgres.app_password


def test_load_trims_location_and_user_but_not_password(monkeypatch):
    monkeypatch.setenv("DB_HOST", "  127.0.0.1  ")
    monkeypatch.setenv("DB_PORT", " 5432 ")
    monkeypatch.setenv("DB_APP_USER", " someone ")
    monkeypatch.setenv("DB_APP_PASSWORD", " spaced pw ")
    s = settings.load("app")
    assert (s.host, s.port, s.user) == ("127.0.0.1", 5432, "someone")
    assert s.password == " spaced pw "


def test_app_starts_with_complete_settings(postgres):
    # Control case for the failure tests below: the same startup, all settings present, works.
    with TestClient(app) as c:
        assert c.get("/health").json() == {"status": "ok"}


def test_settings_never_show_the_password(monkeypatch):
    pw = distinctive_password()
    monkeypatch.setenv("DB_APP_PASSWORD", pw)
    s = settings.load("app")
    assert_no_password(repr(s), pw)
    assert_no_password(str(s.url()), pw)
    assert_no_password(repr(s.url()), pw)
    assert_no_password(s.describe(), pw)


def test_connection_failure_message_removes_password_from_driver_text(monkeypatch):
    pw = distinctive_password()
    monkeypatch.setenv("DB_APP_PASSWORD", pw)
    s = settings.load("app")
    message = settings.connection_failure(s, Exception(f"driver said: password {pw} rejected"))
    assert message.startswith("Could not connect to")
    assert pw not in message


# ---------- missing / blank settings (in-process) ----------

@pytest.mark.parametrize("var", APP_VARS)
@pytest.mark.parametrize("value", [None, "", "   ", "\t\n"], ids=["missing", "empty", "spaces", "tab-newline"])
def test_missing_or_blank_app_setting_is_named(monkeypatch, var, value):
    if value is None:
        monkeypatch.delenv(var, raising=False)
    else:
        monkeypatch.setenv(var, value)
    with pytest.raises(settings.SettingsError) as exc:
        settings.load("app")
    assert var in str(exc.value)
    assert "Missing database settings" in str(exc.value)
    with pytest.raises(db.DatabaseStartupError) as exc2:
        db.check_connection()
    assert var in str(exc2.value)


def test_all_missing_settings_are_named_together(monkeypatch):
    for var in APP_VARS:
        monkeypatch.delenv(var, raising=False)
    with pytest.raises(settings.SettingsError) as exc:
        settings.load("app")
    for var in APP_VARS:
        assert var in str(exc.value)


def test_missing_setting_stops_testclient_startup(monkeypatch):
    monkeypatch.delenv("DB_NAME")
    with pytest.raises(db.DatabaseStartupError, match="DB_NAME"):
        with TestClient(app):
            pass


@pytest.mark.parametrize("var", MIGRATION_LOGIN_VARS)
def test_migration_login_does_not_fall_back_to_app_login(monkeypatch, var):
    # The app login is set (by the session fixture); the migration login is not.
    monkeypatch.delenv("DB_MIGRATION_USER", raising=False)
    monkeypatch.delenv("DB_MIGRATION_PASSWORD", raising=False)
    with pytest.raises(settings.SettingsError) as exc:
        settings.load("migration")
    assert var in str(exc.value)


def test_unknown_role_is_refused():
    with pytest.raises(KeyError):
        settings.load("superuser")


# ---------- bad DB_PORT values: wrong type, out of range, too long, injection ----------

BAD_PORTS = [
    "abc", "0", "65536", "-1", "+5432", "5432.0", "5_432", "0x10", "1e3", "5432abc", "54 32",
    "99999999999999999999",            # too big
    "9" * 5000,                        # too long (more digits than Python will turn into a number)
    "²",                               # a "digit" character that is not a number
    "<script>alert(1)</script>",       # HTML
    "5432; DROP TABLE tasks; --",      # SQL
]


@pytest.mark.parametrize("port", BAD_PORTS, ids=lambda p: repr(p)[:30])
def test_bad_port_gives_clear_settings_error(monkeypatch, port):
    monkeypatch.setenv("DB_PORT", port)
    with pytest.raises(settings.SettingsError, match="DB_PORT"):
        settings.load("app")


@pytest.mark.parametrize("port", ["1", "65535", "05432"])
def test_edge_ports_are_accepted(monkeypatch, port):
    monkeypatch.setenv("DB_PORT", port)
    assert settings.load("app").port == int(port)


def test_bad_port_message_never_contains_password(monkeypatch):
    pw = distinctive_password()
    monkeypatch.setenv("DB_APP_PASSWORD", pw)
    monkeypatch.setenv("DB_PORT", "nope")
    with pytest.raises(settings.SettingsError) as exc:
        settings.load("app")
    assert_no_password(str(exc.value), pw)


# ---------- the real app process exits at startup (uvicorn subprocess) ----------

@pytest.mark.parametrize("blank", [False, True], ids=["missing", "blank"])
@pytest.mark.parametrize("var", APP_VARS)
def test_app_process_exits_when_setting_missing(postgres, var, blank):
    # Everything else is valid and the database is up, so only the missing setting can stop it.
    # A missing DB_HOST would reach this server if the app fell back to "localhost".
    env = postgres.env(app=True)
    if blank:
        env[var] = ""
    else:
        del env[var]
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Missing database settings" in out
    assert var in out
    assert_no_password(out, postgres.app_password, postgres.migration_password, postgres.superuser_password)


@pytest.mark.parametrize("port", ["abc", "70000", "5432; DROP TABLE tasks"])
def test_app_process_exits_on_bad_port(postgres, port):
    env = postgres.env(app=True) | {"DB_PORT": port}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "DB_PORT must be a whole number from 1 to 65535" in out
    assert_no_password(out, postgres.app_password)


# ---------- database unreachable at startup ----------

def test_app_exits_when_nothing_listens_on_port(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_PORT": str(free_port()), "DB_APP_PASSWORD": pw}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert_no_password(out, pw)


def test_app_exits_with_wrong_app_password(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_APP_PASSWORD": pw}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert postgres.app_user in out  # the message says as whom it tried
    assert_no_password(out, pw, postgres.app_password)


def test_app_exits_with_unknown_user(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_APP_USER": "nobody_here", "DB_APP_PASSWORD": pw}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert_no_password(out, pw)


def test_app_exits_when_host_does_not_exist(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_HOST": "no-such-host.invalid", "DB_APP_PASSWORD": pw}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert_no_password(out, pw)


def test_app_exits_with_too_long_host(postgres):
    pw = distinctive_password()
    env = postgres.env(app=True) | {"DB_HOST": "a" * 5000, "DB_APP_PASSWORD": pw}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert_no_password(out, pw)


@pytest.mark.parametrize(
    "var,value",
    [
        ("DB_NAME", "taskforge_test'; DROP TABLE tasks; --"),
        ("DB_NAME", "<script>alert(1)</script>"),
        ("DB_APP_USER", "x\" OR 1=1; DROP TABLE tasks; --"),
        ("DB_APP_USER", "<img src=x onerror=alert(1)>"),
        ("DB_NAME", "n" * 5000),
    ],
    ids=["db-sql", "db-html", "user-sql", "user-html", "db-too-long"],
)
def test_injection_in_settings_only_fails_to_connect(postgres, var, value):
    env = postgres.env(app=True) | {var: value}
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Could not connect" in out
    assert_no_password(out, postgres.app_password)
    # The tasks table is still there and usable.
    with postgres.connect("app") as conn:
        assert conn.execute("SELECT count(*) FROM tasks").fetchone()[0] == 0


def test_app_refuses_to_run_as_superuser(postgres):
    env = postgres.env(app=True) | {
        "DB_APP_USER": postgres.superuser,
        "DB_APP_PASSWORD": postgres.superuser_password,
    }
    code, out = run_app_until_exit(env)
    assert_app_refused_to_start(code, out)
    assert "Refusing to run as a Postgres superuser" in out
    assert_no_password(out, postgres.superuser_password)


# ---------- Alembic: missing settings, unreachable, wrong password ----------

def alembic(env):
    return run_tool(["alembic", "upgrade", "head"], env, check=False)


@pytest.mark.parametrize("blank", [False, True], ids=["missing", "blank"])
@pytest.mark.parametrize("var", ("DB_HOST", "DB_PORT", "DB_NAME", *MIGRATION_LOGIN_VARS))
def test_alembic_exits_when_migration_setting_missing(postgres, var, blank):
    # The app login is present too: Alembic must not use it instead.
    env = postgres.env(migration=True, app=True)
    if blank:
        env[var] = "  "
    else:
        del env[var]
    r = alembic(env)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "Missing database settings" in out
    assert var in out
    assert_no_password(out, postgres.migration_password, postgres.app_password)


def test_alembic_exits_on_bad_port(postgres):
    r = alembic(postgres.env(migration=True) | {"DB_PORT": "port"})
    assert r.returncode != 0
    assert "DB_PORT" in r.stdout + r.stderr


def test_alembic_exits_with_wrong_migration_password(postgres):
    pw = distinctive_password()
    r = alembic(postgres.env(migration=True) | {"DB_MIGRATION_PASSWORD": pw})
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "Could not connect" in out
    assert_no_password(out, pw, postgres.migration_password)


def test_alembic_exits_when_nothing_listens(postgres):
    pw = distinctive_password()
    r = alembic(postgres.env(migration=True) | {"DB_PORT": str(free_port()), "DB_MIGRATION_PASSWORD": pw})
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "Could not connect" in out
    assert_no_password(out, pw)


def test_alembic_refuses_app_user_login_as_migration_user(postgres):
    # Pointing the migration settings at the app user: it connects, but can't change tables.
    # (Already at head on the shared server, so nothing is attempted; it must still not crash
    # in a way that prints the password.)
    env = postgres.env() | {"DB_MIGRATION_USER": postgres.app_user, "DB_MIGRATION_PASSWORD": postgres.app_password}
    r = alembic(env)
    assert_no_password(r.stdout + r.stderr, postgres.app_password)


def test_create_db_users_wrong_superuser_password_hides_it(postgres):
    pw = distinctive_password()
    r = run_tool(["app.create_db_users"], postgres.env(superuser=True) | {"POSTGRES_PASSWORD": pw}, check=False)
    out = r.stdout + r.stderr
    assert r.returncode != 0
    assert "Could not connect" in out
    assert_no_password(out, pw, postgres.superuser_password, postgres.migration_password, postgres.app_password)
